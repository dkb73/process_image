#include "decoder.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <stdexcept>
#include <thread>

#include "common.h"

extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/dict.h>
#include <libavutil/error.h>
#include <libavutil/hwcontext.h>
#include <libavutil/hwcontext_cuda.h>
}

// FFmpeg 5 (libavformat 59) made the codec pointer of av_find_best_stream const and gave the RTSP socket timeout
// the name "timeout". Before that it is "stimeout", and "timeout" means: wait for the camera to connect to us.
#if LIBAVFORMAT_VERSION_MAJOR >= 59
typedef const AVCodec* FoundCodec;
#define FP_RTSP_TIMEOUT "timeout"
#else
typedef AVCodec* FoundCodec;
#define FP_RTSP_TIMEOUT "stimeout"
#endif
#include <cuda.h>
#include <fcntl.h>
#include <poll.h>
#include <unistd.h>

#include <cstring>

// ------------------------------------------------------------------------------------------------ FrameRing
void FrameRing::alloc(int w, int h, int slots, bool fifo, bool zero_copy) {
    w_ = w; h_ = h; fifo_ = fifo; zero_copy_ = zero_copy;
    own_.assign(slots, nullptr); y_.assign(slots, nullptr); uv_.assign(slots, nullptr);
    pitch_.assign(slots, 0); held_.assign(slots, nullptr);
    refs_.assign(slots, 0); writing_.assign(slots, 0); queued_.assign(slots, 0);
    fid_.assign(slots, -1); t_.assign(slots, 0.0); tc_.assign(slots, 0.0);
    if (zero_copy) return;
    size_t pitch = 0;
    for (int s = 0; s < slots; ++s) {
        void* p = nullptr;
        CK(cudaMallocPitch(&p, &pitch, (size_t)w, (size_t)h * 3 / 2));   // Y rows then UV rows, same pitch
        own_[s] = y_[s] = static_cast<uint8_t*>(p);
        uv_[s] = own_[s] + pitch * h;
    }
    own_pitch_ = (int)pitch;
    for (auto& p : pitch_) p = own_pitch_;
}

void FrameRing::free_all() {
    for (auto& b : own_) if (b) { cudaFree(b); b = nullptr; }
    for (auto& f : held_) if (f) av_frame_free(&f);
}

int FrameRing::begin_write() {
    std::lock_guard<std::mutex> g(m_);
    const int S = (int)refs_.size();
    int pick = -1;
    for (int s = 0; s < S && pick < 0; ++s)
        if (refs_[s] == 0 && !writing_[s] && !queued_[s] && (fifo_ || s != latest_)) pick = s;
    if (pick < 0 && fifo_) {   // buffer full: evict the oldest queued frame (processing is more than buffer_s behind)
        for (int s = 0; s < S; ++s)
            if (queued_[s] && refs_[s] == 0 && (pick < 0 || fid_[s] < fid_[pick])) pick = s;
        if (pick >= 0) { queued_[pick] = 0; overflow++; }
    }
    if (pick < 0) return -1;
    writing_[pick] = 1;
    if (held_[pick]) av_frame_unref(held_[pick]);     // give the old surface back to FFmpeg's pool
    return pick;
}

void FrameRing::end_write(int s, int64_t fid, double t_arr, double t_cap, AVFrame* src) {
    if (zero_copy_) {
        if (!held_[s]) held_[s] = av_frame_alloc();
        av_frame_ref(held_[s], src);
    }
    std::lock_guard<std::mutex> g(m_);
    if (zero_copy_) {
        y_[s] = held_[s]->data[0];
        uv_[s] = held_[s]->data[1];
        pitch_[s] = held_[s]->linesize[0];
    }
    writing_[s] = 0;
    fid_[s] = fid;
    t_[s] = t_arr;
    tc_[s] = t_cap;
    latest_ = s;
    if (fifo_) queued_[s] = 1;
    arrived++;
}

int FrameRing::acquire_latest(int64_t after, int64_t& fid, double& t_arr, double& t_cap) {
    std::lock_guard<std::mutex> g(m_);
    if (latest_ < 0 || fid_[latest_] <= after || writing_[latest_]) return -1;
    refs_[latest_]++;
    fid = fid_[latest_]; t_arr = t_[latest_]; t_cap = tc_[latest_];
    return latest_;
}

int FrameRing::acquire_next(int64_t after, int64_t& fid, double& t_arr, double& t_cap) {
    std::lock_guard<std::mutex> g(m_);
    int best = -1;
    for (int s = 0; s < (int)refs_.size(); ++s)
        if (queued_[s] && fid_[s] > after && (best < 0 || fid_[s] < fid_[best])) best = s;
    if (best < 0) return -1;
    queued_[best] = 0;
    refs_[best]++;
    fid = fid_[best]; t_arr = t_[best]; t_cap = tc_[best];
    return best;
}

int64_t FrameRing::peek(int64_t after, double& t_cap) {
    std::lock_guard<std::mutex> g(m_);
    if (!fifo_) {
        if (latest_ < 0 || writing_[latest_] || fid_[latest_] <= after) return -1;
        t_cap = tc_[latest_];
        return fid_[latest_];
    }
    int best = -1;
    for (int s = 0; s < (int)refs_.size(); ++s)
        if (queued_[s] && fid_[s] > after && (best < 0 || fid_[s] < fid_[best])) best = s;
    if (best < 0) return -1;
    t_cap = tc_[best];
    return fid_[best];
}

bool FrameRing::resize_if_idle(int w, int h) {
    std::lock_guard<std::mutex> g(m_);
    if (!zero_copy_) return w == w_ && h == h_;       // owned buffers have a fixed size
    for (auto& q : queued_) q = 0;                    // frames of the old size not taken yet: dropped
    latest_ = -1;
    for (size_t s = 0; s < refs_.size(); ++s)
        if (refs_[s] > 0 || writing_[s]) return false;
    w_ = w;
    h_ = h;
    return true;
}

int FrameRing::queued() {
    std::lock_guard<std::mutex> g(m_);
    int n = 0;
    for (char q : queued_) n += q;
    return n;
}

void FrameRing::addref(int s) {
    std::lock_guard<std::mutex> g(m_);
    refs_[s]++;
}

void FrameRing::release(int s) {
    std::lock_guard<std::mutex> g(m_);
    refs_[s]--;
}

// ------------------------------------------------------------------------------------------------ VideoDecoder
static enum AVPixelFormat pick_cuda(AVCodecContext*, const enum AVPixelFormat* fmts) {
    for (const enum AVPixelFormat* p = fmts; *p != AV_PIX_FMT_NONE; ++p)
        if (*p == AV_PIX_FMT_CUDA) return *p;
    std::fprintf(stderr, "decoder: CUDA output format not offered\n");
    return AV_PIX_FMT_NONE;
}

VideoDecoder::VideoDecoder(const std::string& path, AVBufferRef* hw) {
    if (avformat_open_input(&fmt_, path.c_str(), nullptr, nullptr) < 0) throw std::runtime_error("open " + path);
    if (avformat_find_stream_info(fmt_, nullptr) < 0) throw std::runtime_error("stream info " + path);
    FoundCodec codec = nullptr;
    stream_ = av_find_best_stream(fmt_, AVMEDIA_TYPE_VIDEO, -1, -1, &codec, 0);
    if (stream_ < 0) throw std::runtime_error("no video stream " + path);
    AVStream* st = fmt_->streams[stream_];
    cc_ = avcodec_alloc_context3(codec);
    avcodec_parameters_to_context(cc_, st->codecpar);
    cc_->hw_device_ctx = av_buffer_ref(hw);
    cc_->get_format = pick_cuda;
    cc_->thread_count = 1;
    cc_->extra_hw_frames = 2;
    if (avcodec_open2(cc_, codec, nullptr) < 0) throw std::runtime_error("codec open " + path);
    AVRational r = st->avg_frame_rate.num ? st->avg_frame_rate : st->r_frame_rate;
    fps_ = r.num ? av_q2d(r) : 10.0;
    w_ = cc_->width;
    h_ = cc_->height;
    // colour matrix from the stream tags; untagged streams: BT.709 for HD, BT.601 for SD (FFmpeg's convention)
    matrix_ = cc_->colorspace == AVCOL_SPC_BT709 ? 1
            : (cc_->colorspace == AVCOL_SPC_UNSPECIFIED ? (h_ >= 720 ? 1 : 0) : 0);
    pkt_ = av_packet_alloc();
    frame_ = av_frame_alloc();
}

VideoDecoder::VideoDecoder(const std::string& pipe_path, AVBufferRef* hw, int w, int h, double fps) {
    // non-blocking open: the sender may connect later; next_live() polls
    fd_ = open(pipe_path.c_str(), O_RDONLY | O_NONBLOCK);
    if (fd_ < 0) throw std::runtime_error("open " + pipe_path);
    const AVCodec* codec = avcodec_find_decoder(AV_CODEC_ID_H264);
    if (!codec) throw std::runtime_error("no H.264 decoder");
    cc_ = avcodec_alloc_context3(codec);
    cc_->hw_device_ctx = av_buffer_ref(hw);
    cc_->get_format = pick_cuda;
    cc_->thread_count = 1;
    cc_->extra_hw_frames = 2;
    cc_->flags |= AV_CODEC_FLAG_LOW_DELAY;      // camera streams have no reordering: output each frame at once
    cc_->pkt_timebase = AVRational{1, 1000000};
    if (avcodec_open2(cc_, codec, nullptr) < 0) throw std::runtime_error("codec open (live)");
    fps_ = fps;
    w_ = w;
    h_ = h;
    matrix_ = h_ >= 720 ? 1 : 0;
    pkt_ = av_packet_alloc();
    frame_ = av_frame_alloc();
    buf_.resize(1 << 20);
    hw_ = av_buffer_ref(hw);
}

VideoDecoder::~VideoDecoder() {
    for (int64_t k = std::max<int64_t>(0, piece_no_ - 8); k < piece_no_; ++k)
        std::remove((vdir_ + "/cam" + std::to_string(vcam_) + "." + std::to_string(k) + ".fpv").c_str());
    av_frame_free(&frame_);
    av_packet_free(&pkt_);
    avcodec_free_context(&cc_);
    avcodec_free_context(&ncc_);
    if (fmt_) avformat_close_input(&fmt_);
    if (fd_ >= 0) close(fd_);
    av_buffer_unref(&hw_);
}

// ---- live camera read from a network address
static std::string av_err(int e) {
    char b[AV_ERROR_MAX_STRING_SIZE] = {0};
    av_strerror(e, b, sizeof(b));
    return b;
}

void VideoDecoder::set_url(const std::string& url) {
    std::lock_guard<std::mutex> g(url_m_);
    url_next_ = url;
    url_changed_ = true;
}

bool VideoDecoder::take_status(CamStatus& out) {
    if (!st_new_) return false;
    st_new_ = false;
    out = st_;
    return true;
}

void VideoDecoder::set_status(CamStatus::State s, const std::string& detail) {
    st_ = CamStatus{s, s == CamStatus::Online ? w_ : 0, s == CamStatus::Online ? h_ : 0,
                    s == CamStatus::Online ? fps_ : 0.0, s == CamStatus::Online ? codec_ : std::string(), detail};
    st_new_ = true;
}

// libavformat asks this during every blocking network call: stop on shutdown, on a new address, or when too slow
int VideoDecoder::interrupt_cb(void* self) {
    auto* d = static_cast<VideoDecoder*>(self);
    return d->abort_.load() || d->url_changed_.load() || now_s() > d->io_deadline_;
}

bool VideoDecoder::net_open() {
    auto fail = [&](const std::string& why) {
        net_close(abort_ || url_changed_ ? std::string() : why);   // shutdown or a new address: nothing to report
        return false;
    };
    fmt_ = avformat_alloc_context();
    fmt_->interrupt_callback.callback = interrupt_cb;
    fmt_->interrupt_callback.opaque = this;
    AVDictionary* o = nullptr;
    if (file_) {
        // A file somebody uploaded: nothing in it may make the reader open another file or a network address
        // (playlists and the like), so only the file protocol and plain video containers are allowed.
        av_dict_set(&o, "protocol_whitelist", "file", 0);
        av_dict_set(&o, "format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mpegts,h264,hevc", 0);
    } else {
        const char* tr = std::getenv("FP_RTSP_TRANSPORT");        // tcp (default) or udp
        av_dict_set(&o, "rtsp_transport", tr && *tr ? tr : "tcp", 0);
        av_dict_set(&o, FP_RTSP_TIMEOUT, "5000000", 0);                 // socket timeout, microseconds
        av_dict_set(&o, "allowed_media_types", "video", 0);
        av_dict_set(&o, "analyzeduration", "1000000", 0);         // at most 1 s of stream to learn the frame rate
        av_dict_set(&o, "probesize", "2000000", 0);
    }
    io_deadline_ = now_s() + 10.0;
    int r = avformat_open_input(&fmt_, url_.c_str(), nullptr, &o);  // frees fmt_ itself when it fails
    av_dict_free(&o);
    if (r < 0) {
        fmt_ = nullptr;
        if (file_) return fail("cannot open the video file: " + av_err(r));
        return fail(r == AVERROR_EXIT ? "no answer within 10 s" : "cannot connect: " + av_err(r));
    }
    io_deadline_ = now_s() + 10.0;
    if ((r = avformat_find_stream_info(fmt_, nullptr)) < 0)
        return fail(r == AVERROR_EXIT ? "connected, but no video within 10 s" : "no stream information: " + av_err(r));
    FoundCodec codec = nullptr;
    stream_ = av_find_best_stream(fmt_, AVMEDIA_TYPE_VIDEO, -1, -1, &codec, 0);
    if (stream_ < 0 || !codec) return fail("no video stream this build can decode");
    AVStream* st = fmt_->streams[stream_];
    codec_ = avcodec_get_name(st->codecpar->codec_id);
    vcodec_ = st->codecpar->codec_id == AV_CODEC_ID_H264 ? 1 : st->codecpar->codec_id == AV_CODEC_ID_HEVC ? 2 : 0;
    if (file_) vcodec_ = 0;     // a file's frames are not relayed as they are (most containers do not hold Annex B)
    ncc_ = avcodec_alloc_context3(codec);
    avcodec_parameters_to_context(ncc_, st->codecpar);
    ncc_->hw_device_ctx = av_buffer_ref(hw_);
    ncc_->get_format = pick_cuda;
    ncc_->thread_count = 1;
    ncc_->extra_hw_frames = 2;
    ncc_->flags |= AV_CODEC_FLAG_LOW_DELAY;
    ncc_->pkt_timebase = st->time_base;
    if (avcodec_open2(ncc_, codec, nullptr) < 0) return fail("cannot open the " + codec_ + " decoder");
    // frame rate as the stream states it; a value outside 1..120 is not believed (measured below instead)
    auto rate = [](AVRational q) { return q.num > 0 && q.den > 0 ? av_q2d(q) : 0.0; };
    double f = rate(st->avg_frame_rate);
    if (f < 1.0 || f > 120.0) f = rate(st->r_frame_rate);
    if (f < 1.0 || f > 120.0) f = 25.0;
    fps_ = fps_fix_ > 0 ? fps_fix_ : std::round(f * 100.0) / 100.0;
    announced_ = false;
    since_open_ = rejected_ = n_meas_ = 0;
    m_prev_ = 0;
    measured_ = fps_fix_ > 0 || file_;      // a file is read at the rate it states: nothing to measure
    file_n_ = 0;
    return true;
}

void VideoDecoder::net_close(const std::string& why) {
    if (relaying_) {                                    // the frames read so far still go out
        relay_pump(true);
        relay_flush();
    }
    avcodec_free_context(&ncc_);
    if (fmt_) avformat_close_input(&fmt_);
    if (why.empty()) return;                            // a new address or a detach: nothing to report
    t_retry_ = now_s() + retry_s_;
    char tail[48];
    std::snprintf(tail, sizeof(tail), "; next try in %.0f s", retry_s_);
    set_status(CamStatus::Offline, why + tail);
    retry_s_ = std::min(retry_s_ * 2.0, 10.0);
}

// ---- video relay: the compressed frames of a network camera, about a second per file
// True when an Annex B access unit starts a key picture: H.264 IDR, H.265 IRAP. Stops at the first slice.
static bool annexb_key(const uint8_t* d, size_t n, bool hevc) {
    for (size_t i = 0; i + 3 < n; ++i) {
        if (d[i] || d[i + 1] || d[i + 2] != 1) continue;
        const int t = hevc ? (d[i + 3] >> 1) & 0x3F : d[i + 3] & 0x1F;
        if (hevc ? (t >= 16 && t <= 21) : t == 5) return true;
        if (hevc ? t < 32 : (t >= 1 && t <= 4)) return false;     // another kind of slice
        i += 2;
    }
    return false;
}

bool VideoDecoder::take_piece(VideoPiece& out) {
    if (pieces_.empty()) return false;
    out = std::move(pieces_.front());
    pieces_.pop_front();
    return true;
}

void VideoDecoder::relay_drop() {
    pend_.clear();
    piece_.clear();
    piece_bytes_ = 0;
}

// The packet just read gets a number that travels through the decoder as its pts, so the frame that comes out of it
// (possibly several packets later, and in display order) can be matched to it.
void VideoDecoder::relay_packet() {
    const int64_t id = pkt_id_++;
    pkt_->pts = id;
    pkt_->dts = AV_NOPTS_VALUE;
    const bool on = relay_ && vcodec_ != 0;
    if (on != relaying_) {
        relaying_ = on;
        relay_drop();
    }
    if (!on) return;
    RelayAU a{id, -1, annexb_key(pkt_->data, (size_t)pkt_->size, vcodec_ == 2), false, t_arr_, {}};
    if (a.key) {            // parameter sets first: some cameras send them only once, when the connection opens
        const AVCodecParameters* par = fmt_->streams[stream_]->codecpar;
        const uint8_t* x = par->extradata;
        if (par->extradata_size > 4 && !x[0] && !x[1] && (x[2] == 1 || (!x[2] && x[3] == 1)))
            a.data.assign(x, x + par->extradata_size);
    }
    a.data.insert(a.data.end(), pkt_->data, pkt_->data + pkt_->size);
    pend_.push_back(std::move(a));
}

void VideoDecoder::relay_frame() {
    if (!relaying_) return;
    for (auto& a : pend_)
        if (a.id == frame_->pts) {
            a.seq = seq_;
            a.done = true;
            break;
        }
    relay_pump(false);
}

void VideoDecoder::relay_pump(bool all) {
    const double now = now_s();
    while (!pend_.empty()) {
        RelayAU& a = pend_.front();
        // A packet whose frame never came out (damaged, or dropped by the decoder) goes on without a number once it
        // has waited 2 s or 32 newer packets are behind it: whoever decodes the stream still needs it.
        if (!a.done && !all && pend_.size() <= 32 && now - a.t < 2.0) break;
        if (!piece_.empty() && ((a.key && now - piece_t0_ >= 0.5) || piece_.size() >= FPV_MAX_FRAMES ||
                                piece_bytes_ + a.data.size() > FPV_MAX_BYTES))
            relay_flush();          // a piece starts at a key frame when one comes; never more than 240 frames or 6 MB
        if (piece_.empty()) piece_t0_ = now;
        piece_bytes_ += a.data.size();
        piece_.push_back(std::move(a));
        pend_.pop_front();
    }
    if (!piece_.empty() && now - piece_t0_ >= 1.0) relay_flush();
}

// One piece = one file, little-endian:
//   "FPV1", u8 camera, u8 codec (1 H.264, 2 H.265; with FPV_DRAWN added: the boxes are drawn in the picture),
//   u16 frames, u16 width, u16 height, u32 frames per second x 1000,
//   f64 arrival time of the first frame (seconds since 1970)
//   per frame: u64 frame number (all ones: no result for it), u32 bytes, u8 key frame, 3 zero bytes
//   the frames, Annex B, back to back, in stream order
// Written under a temporary name and renamed, so a reader never sees half a file.
size_t write_fpv(const std::string& path, int cam, int codec, int w, int h, double fps, double t_first,
                 const std::vector<FpvFrame>& frames) {
    const size_t n = frames.size();
    if (!n) return 0;
    std::vector<uint8_t> head(24 + 16 * n, 0);
    auto put = [&](size_t at, uint64_t v, int bytes) { for (int i = 0; i < bytes; ++i) head[at + i] = (uint8_t)(v >> (8 * i)); };
    std::memcpy(head.data(), "FPV1", 4);
    head[4] = (uint8_t)cam;
    head[5] = (uint8_t)codec;
    put(6, n, 2);
    put(8, (uint64_t)w, 2);
    put(10, (uint64_t)h, 2);
    put(12, (uint64_t)std::llround(fps * 1000.0), 4);
    std::memcpy(head.data() + 16, &t_first, 8);
    size_t total = head.size();
    for (size_t i = 0; i < n; ++i) {
        put(24 + 16 * i, (uint64_t)frames[i].seq, 8);        // -1 becomes all ones
        put(24 + 16 * i + 8, frames[i].size, 4);
        head[24 + 16 * i + 12] = frames[i].key ? 1 : 0;
        total += frames[i].size;
    }
    const std::string tmp = path + ".tmp";
    bool ok = false;
    if (FILE* f = std::fopen(tmp.c_str(), "wb")) {
        ok = std::fwrite(head.data(), 1, head.size(), f) == head.size();
        for (size_t i = 0; ok && i < n; ++i) ok = std::fwrite(frames[i].data, 1, frames[i].size, f) == frames[i].size;
        ok = std::fclose(f) == 0 && ok;
        ok = ok && std::rename(tmp.c_str(), path.c_str()) == 0;
        if (!ok) std::remove(tmp.c_str());
    }
    return ok ? total : 0;
}

void VideoDecoder::relay_flush() {
    if (piece_.empty()) return;
    std::vector<FpvFrame> frames;
    frames.reserve(piece_.size());
    for (const RelayAU& a : piece_) frames.push_back(FpvFrame{a.seq, a.key, a.data.data(), a.data.size()});
    const std::string base = vdir_ + "/cam" + std::to_string(vcam_) + ".";
    const std::string path = base + std::to_string(piece_no_) + ".fpv";
    if (const size_t bytes = write_fpv(path, vcam_, vcodec_, w_, h_, fps_, piece_[0].t, frames)) {
        pieces_.push_back(VideoPiece{path, piece_[0].seq, (int)piece_.size(), piece_[0].key, bytes});
        if (pieces_.size() > 8) pieces_.pop_front();
    }
    if (piece_no_ >= 4) std::remove((base + std::to_string(piece_no_ - 4) + ".fpv").c_str());   // nobody took it
    ++piece_no_;
    piece_.clear();
    piece_bytes_ = 0;
}

AVFrame* VideoDecoder::next_net() {
    if (!fmt_) {
        if (now_s() < t_retry_) {
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
            return nullptr;
        }
        if (!net_open()) return nullptr;
    }
    if (relaying_) relay_pump(false);                            // a piece is written on time even when no frame comes
    av_frame_unref(frame_);
    bool got = avcodec_receive_frame(ncc_, frame_) == 0;         // a frame may already be waiting in the decoder
    for (int guard = 0; !got && guard < 32; ++guard) {
        io_deadline_ = now_s() + 5.0;
        const int r = av_read_frame(fmt_, pkt_);
        // When the deadline passes inside a read, libavformat first hands back the frame its parser was still holding
        // and reports the failure only on the next call: treat that late packet as the timeout it is.
        const bool late = r >= 0 && now_s() > io_deadline_;
        if (r == AVERROR_EOF && file_ && since_open_ > 0 && !abort_ && !url_changed_) {
            // The end of a video file: from its start again. Only the demuxer is rewound, as in next(): the decoder
            // gives the last frames of this round out when the first key frame of the next one reaches it.
            if (av_seek_frame(fmt_, stream_, 0, AVSEEK_FLAG_BACKWARD) >= 0 ||
                av_seek_frame(fmt_, -1, 0, AVSEEK_FLAG_BYTE) >= 0)       // a raw stream has no times to seek by
                continue;
            net_close("");              // it cannot be rewound: open it again, at once and without a report
            t_retry_ = 0;
            return nullptr;
        }
        if (r < 0 || late) {
            if (late) av_packet_unref(pkt_);
            if (abort_ || url_changed_) net_close("");
            else net_close(r == AVERROR_EOF ? (file_ ? "no frame of the video file could be decoded" : "the camera closed the stream")
                           : late || r == AVERROR_EXIT || r == AVERROR(ETIMEDOUT) ? "no video for 5 s"
                           : "read failed: " + av_err(r));
            return nullptr;
        }
        if (pkt_->stream_index != stream_) {
            av_packet_unref(pkt_);
            continue;
        }
        if (file_) {                    // a file is there all at once: hand its frames on at the file's frame rate
            double now = now_s();
            if (file_n_ == 0 || now - (file_t0_ + file_n_ / fps_) > 1.0) {      // first frame, or more than 1 s late
                file_t0_ = now;
                file_n_ = 0;
            }
            const double due = file_t0_ + file_n_ / fps_;
            while ((now = now_s()) < due && !abort_ && !url_changed_)
                std::this_thread::sleep_for(std::chrono::duration<double>(std::min(due - now, 0.05)));
            ++file_n_;
        }
        t_arr_ = now_s();
        relay_packet();
        const int sr = avcodec_send_packet(ncc_, pkt_);
        av_packet_unref(pkt_);
        if (sr < 0) {                                              // e.g. packets before the first key frame
            if (++rejected_ > 600) {
                net_close("the GPU decoder does not accept this " + codec_ + " stream");
                return nullptr;
            }
            continue;
        }
        av_frame_unref(frame_);
        got = avcodec_receive_frame(ncc_, frame_) == 0;
    }
    if (!got) return nullptr;
    if (frame_->width != w_ || frame_->height != h_) announced_ = false;    // a new frame size is reported again
    w_ = frame_->width;
    h_ = frame_->height;
    matrix_ = frame_->colorspace == AVCOL_SPC_BT709 ? 1 : (frame_->colorspace == AVCOL_SPC_UNSPECIFIED ? (h_ >= 720 ? 1 : 0) : 0);
    seq_ = ++net_seq_;                    // frame numbers keep counting across reconnects
    relay_frame();
    retry_s_ = 1.0;
    rejected_ = 0;
    // The stated frame rate can be wrong (some cameras state none, or twice the real one). Measure it once per
    // address: over 8 s, starting 3 s after the first frame (the first second of a connection arrives in a burst).
    // A measured rate more than 20% off replaces the stated one only when the next 8 s give the same rate again:
    // with many cameras starting at once a backlog can still be arriving, and that rate does not repeat.
    ++since_open_;
    if (!measured_) {
        if (since_open_ == 1) {
            t_first_ = t_arr_;
        } else if (n_meas_ == 0) {
            if (t_arr_ - t_first_ >= 3.0) { t_meas_ = t_arr_; n_meas_ = since_open_; }
        } else if (t_arr_ - t_meas_ >= 8.0) {
            const double m = (since_open_ - n_meas_) / (t_arr_ - t_meas_);
            if (!(m >= 1.0 && m <= 120.0 && std::fabs(m - fps_) > 0.2 * fps_)) {
                measured_ = true;         // the stated rate holds
            } else if (m_prev_ > 0 && std::fabs(m - m_prev_) <= 0.1 * m_prev_) {
                measured_ = true;
                fps_ = fps_fix_ = std::round((m + m_prev_) / 2);
                announced_ = false;       // report the camera again with the corrected rate
            } else {
                m_prev_ = m;              // measure once more
                t_meas_ = t_arr_;
                n_meas_ = since_open_;
            }
        }
    }
    if (!announced_) {
        announced_ = true;
        set_status(CamStatus::Online, "");
    }
    return frame_;
}

AVFrame* VideoDecoder::next_live() {
    if (url_changed_) {
        std::string u;
        {
            std::lock_guard<std::mutex> g(url_m_);
            u = url_next_;
            url_changed_ = false;
        }
        net_close("");
        url_ = u;
        net_ = !u.empty();
        file_ = net_ && u.find("://") == std::string::npos;
        t_retry_ = 0;
        retry_s_ = 1.0;
        fps_fix_ = 0;
        if (!net_) set_status(CamStatus::Offline, "detached");
    }
    if (net_) return next_net();
    // a frame may already be waiting in the decoder
    av_frame_unref(frame_);
    if (avcodec_receive_frame(cc_, frame_) == 0) goto got;
    for (int guard = 0; guard < 64; ++guard) {
        size_t need = 16;
        if (have_ >= 16) {
            uint32_t magic, len;
            std::memcpy(&magic, buf_.data(), 4);
            std::memcpy(&len, buf_.data() + 4, 4);
            if (magic != 0x55415046u || len > (64u << 20)) {       // 'FPAU' little-endian; stream out of step
                std::fprintf(stderr, "[live] bad frame header, closing camera stream\n");
                eof_ = true;
                return nullptr;
            }
            need = 16 + (size_t)len;
            if (buf_.size() < need + AV_INPUT_BUFFER_PADDING_SIZE) buf_.resize(need + AV_INPUT_BUFFER_PADDING_SIZE);
        }
        if (have_ < need) {
            pollfd p{fd_, POLLIN, 0};
            const int pr = poll(&p, 1, 100);
            if (pr <= 0) return nullptr;                               // nothing yet
            const ssize_t r = read(fd_, buf_.data() + have_, need - have_);
            if (r > 0) { have_ += (size_t)r; started_ = true; continue; }
            if (r == 0 || (p.revents & (POLLHUP | POLLERR))) {         // no writer (yet), or the writer left
                if (started_) eof_ = true;
                else std::this_thread::sleep_for(std::chrono::milliseconds(20));
                return nullptr;
            }
            return nullptr;
        }
        if (have_ < 16) continue;
        // one complete access unit
        uint32_t len;
        uint64_t seq;
        std::memcpy(&len, buf_.data() + 4, 4);
        std::memcpy(&seq, buf_.data() + 8, 8);
        t_arr_ = now_s();
        std::memset(buf_.data() + 16 + len, 0, AV_INPUT_BUFFER_PADDING_SIZE);
        av_packet_unref(pkt_);
        pkt_->data = buf_.data() + 16;
        pkt_->size = (int)len;
        pkt_->pts = pkt_->dts = (int64_t)seq;
        const int sr = avcodec_send_packet(cc_, pkt_);
        pkt_->data = nullptr;
        pkt_->size = 0;
        have_ = 0;
        if (sr < 0) continue;                                          // undecodable unit (e.g. before the first keyframe)
        av_frame_unref(frame_);
        if (avcodec_receive_frame(cc_, frame_) == 0) goto got;
    }
    return nullptr;
got:
    seq_ = frame_->pts;
    w_ = frame_->width;       // the camera's own size; the decode loop makes the ring follow it
    h_ = frame_->height;
    matrix_ = frame_->colorspace == AVCOL_SPC_BT709 ? 1 : (frame_->colorspace == AVCOL_SPC_UNSPECIFIED ? (h_ >= 720 ? 1 : 0) : 0);
    return frame_;
}

AVFrame* VideoDecoder::next() {
    if (fd_ >= 0) return next_live();
    for (int guard = 0; guard < 100000; ++guard) {
        av_frame_unref(frame_);
        int r = avcodec_receive_frame(cc_, frame_);
        if (r == 0) return frame_;
        if (r != AVERROR(EAGAIN)) return nullptr;
        int rr = av_read_frame(fmt_, pkt_);
        if (rr < 0) {
            // end of the test clip: rewind the demuxer only. Flushing or draining the decoder at every loop makes
            // all cameras on the same clip reset NVDEC at once (a multi-second stall); a live camera never does this.
            av_seek_frame(fmt_, stream_, 0, AVSEEK_FLAG_BACKWARD);
            continue;
        }
        if (pkt_->stream_index == stream_) avcodec_send_packet(cc_, pkt_);
        av_packet_unref(pkt_);
    }
    return nullptr;
}

// ------------------------------------------------------------------------------------------------ DecodePool
namespace {
struct HwDev {
    AVBufferRef* ref = nullptr;
    cudaStream_t stream = nullptr;
};
std::mutex g_hw_m;
std::vector<HwDev> g_hw;
}  // namespace

static HwDev& hw_dev(int t) {
    std::lock_guard<std::mutex> g(g_hw_m);
    if ((int)g_hw.size() <= t) g_hw.resize(t + 1);
    HwDev& d = g_hw[t];
    if (!d.ref) {
        CK(cudaFree(nullptr));                         // runtime primary context exists (flags set in main)
        CUcontext ctx = nullptr;
        CUdevice dev = 0;
        if (cuDeviceGet(&dev, 0) != CUDA_SUCCESS || cuDevicePrimaryCtxRetain(&ctx, dev) != CUDA_SUCCESS)
            throw std::runtime_error("cuDevicePrimaryCtxRetain failed");
        int lo, hi;
        CK(cudaDeviceGetStreamPriorityRange(&lo, &hi));
        CK(cudaStreamCreateWithPriority(&d.stream, cudaStreamNonBlocking, hi));
        d.ref = av_hwdevice_ctx_alloc(AV_HWDEVICE_TYPE_CUDA);
        auto* dc = reinterpret_cast<AVHWDeviceContext*>(d.ref->data);
        auto* hw = static_cast<AVCUDADeviceContext*>(dc->hwctx);
        hw->cuda_ctx = ctx;
        hw->stream = reinterpret_cast<CUstream>(d.stream);
        if (av_hwdevice_ctx_init(d.ref) < 0) throw std::runtime_error("av_hwdevice_ctx_init(cuda) failed");
    }
    return d;
}

AVBufferRef* DecodePool::hw_device(int t) { return hw_dev(t).ref; }
cudaStream_t DecodePool::hw_stream(int t) { return hw_dev(t).stream; }

DecodePool::DecodePool(std::vector<CamSource*> cams, int threads, DecodedSink* sink)
    : cams_(std::move(cams)), nthreads_(std::max(1, std::min<int>(threads, (int)cams_.size()))), sink_(sink) {}

DecodePool::~DecodePool() { stop(); }

void DecodePool::start(double t0) {
    for (size_t i = 0; i < cams_.size(); ++i) {   // stagger cameras across one frame period, like unsynchronised cameras
        cams_[i]->period = 1.0 / cams_[i]->dec->fps();
        cams_[i]->fps_set = cams_[i]->dec->fps();
        cams_[i]->next_due = t0 + cams_[i]->period * (double)(i % 97) / 97.0;
    }
    run_ = true;
    for (int t = 0; t < nthreads_; ++t) th_.emplace_back(&DecodePool::loop, this, t);
}

void DecodePool::stop() {
    run_ = false;
    for (auto* c : cams_) if (c->dec) c->dec->abort();
    for (auto& t : th_) if (t.joinable()) t.join();
    th_.clear();
}

void DecodePool::loop(int t) {
    std::vector<CamSource*> mine;
    for (size_t i = t; i < cams_.size(); i += nthreads_) mine.push_back(cams_[i]);
    cudaStream_t ff = hw_stream(t);     // FFmpeg's copies for this thread's decoders run here (high priority)
    char name[32];
    std::snprintf(name, sizeof(name), "decode%d", t);
    name_thread(name);
    while (run_ && !mine.empty() && mine[0]->dec->live()) {
        // live camera (one per thread): frames arrive at the camera's own pace; capture time = arrival time
        CamSource* c = mine[0];
        if (c->dec->eof()) { std::this_thread::sleep_for(std::chrono::milliseconds(50)); continue; }
        AVFrame* f = c->dec->next();
        CamStatus st;
        if (sink_ && c->dec->take_status(st)) sink_->on_camera(c->id, st);
        VideoPiece vp;
        while (sink_ && c->dec->take_piece(vp)) sink_->on_video(c->id, vp);
        if (!f) continue;
        CK(cudaStreamSynchronize(ff));
        c->fid = c->dec->seq();
        // the camera's size or frame rate differs from what its ring was set up for (a network camera connected,
        // or changed its stream): the pipeline switches once no frame of the old size is in use
        if (f->width != c->ring.w() || f->height != c->ring.h() || c->dec->fps() != c->fps_set) {
            if (!sink_ || !sink_->on_format(c, f->width, f->height, c->dec->fps())) continue;
        }
        if (sink_) sink_->on_decoded(c, f, ff);     // every frame, analysed or not: the video somebody watches
        if (c->fid > 0 && std::floor(c->fid * c->ratio) == std::floor((c->fid - 1) * c->ratio)) continue;   // not due
        int slot = c->ring.begin_write();
        if (slot < 0) { c->ring.dropped++; continue; }
        c->ring.end_write(slot, c->fid, now_s(), c->dec->t_arrival(), f);
        if (sink_) sink_->on_frame();
    }
    while (run_) {
        CamSource* c = *std::min_element(mine.begin(), mine.end(),
                                         [](CamSource* a, CamSource* b) { return a->next_due < b->next_due; });
        double wait = c->next_due - now_s();
        if (wait > 0) {
            std::this_thread::sleep_for(std::chrono::duration<double>(std::min(wait, 0.02)));
            continue;
        }
        const double t_cap = c->next_due;      // when the camera would have delivered this frame
        c->next_due += c->period;
        AVFrame* f;
        {
            Nvtx r("nvdec");
            f = c->dec->next();
            CK(cudaStreamSynchronize(ff));      // FFmpeg's surface copy is complete before anyone reads the frame
        }
        if (!f) continue;
        c->fid++;
        if (c->ring.fifo() && c->fid > 0 &&
            std::floor(c->fid * c->ratio) == std::floor((c->fid - 1) * c->ratio)) continue;   // not due
        int slot = c->ring.begin_write();
        if (slot < 0) { c->ring.dropped++; continue; }
        if (!c->ring.zero_copy()) {
            Nvtx r("ring_copy");
            CK(cudaMemcpy2DAsync(c->ring.wy(slot), c->ring.copy_pitch(), f->data[0], f->linesize[0], c->ring.w(),
                                 c->ring.h(), cudaMemcpyDeviceToDevice, ff));
            CK(cudaMemcpy2DAsync(c->ring.wuv(slot), c->ring.copy_pitch(), f->data[1], f->linesize[1], c->ring.w(),
                                 c->ring.h() / 2, cudaMemcpyDeviceToDevice, ff));
            CK(cudaStreamSynchronize(ff));
        }
        c->ring.end_write(slot, c->fid, now_s(), t_cap, f);
        if (sink_) sink_->on_frame();
    }
}
