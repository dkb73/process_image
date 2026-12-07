#include "annotate.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "common.h"

extern "C" {
#include <libavcodec/avcodec.h>
#include <libavutil/dict.h>
#include <libavutil/error.h>
#include <libavutil/hwcontext.h>
}

namespace {

const double WAIT_S = 0.5;      // a frame waits this long for its boxes, then goes out with the newest ones there are
const double QUEUE_S = 0.75;    // frames waiting for boxes: at most this much video (WAIT_S and a margin) ...
const size_t QUEUE_MIN = 8, QUEUE_MAX = 30;     // ... but 8 to 30 frames, each a full picture in GPU memory
const size_t BOXES_KEPT = 96;   // results waiting for their frame: about 3 s at 30 frames a second
const int IDLE_MS = 15;         // the worker looks again this often when nothing wakes it
const double PIECE_S = 0.2;     // one file holds about this much video
const int KEEP_FILES = 20;      // files nobody took are removed once this many newer ones exist (4 s)
const double BITS_PER_PIXEL = 0.08;     // of the encoded video: 2.2 Mbit/s at 1280x720 and 30 frames a second
const int WRITE_FAILS = 3;      // files in a row that cannot be written before the video is given up

struct Yuv { unsigned char y, u, v; };

// 0xRRGGBB -> limited-range YUV with the frame's matrix (0 = BT.601, 1 = BT.709)
Yuv yuv_of(unsigned rgb, int matrix) {
    const double r = ((rgb >> 16) & 255) / 255.0, g = ((rgb >> 8) & 255) / 255.0, b = (rgb & 255) / 255.0;
    const double kr = matrix ? 0.2126 : 0.299, kb = matrix ? 0.0722 : 0.114;
    const double y = kr * r + (1.0 - kr - kb) * g + kb * b;
    auto u8 = [](double v) { return (unsigned char)std::lround(std::min(255.0, std::max(0.0, v))); };
    return Yuv{u8(16.0 + 219.0 * y), u8(128.0 + 224.0 * (b - y) / (2.0 * (1.0 - kb))),
               u8(128.0 + 224.0 * (r - y) / (2.0 * (1.0 - kr)))};
}

// the colours the camera page gives zones 1, 2, 3 ...
const unsigned PALETTE[8] = {0x3b82f6, 0x22a565, 0xf08c2e, 0xa855f7, 0xe5484d, 0x0fb5ae, 0xd4a700, 0xe0457b};

// The font has ASCII only: every other character of a UTF-8 text becomes one '?'.
std::string ascii(const std::string& s) {
    std::string o;
    for (unsigned char ch : s) {
        if (ch >= 32 && ch < 127) o += (char)ch;
        else if (ch >= 0xC0 || ch < 32 || ch == 127) o += '?';      // first byte of a longer character, or a control
    }
    return o;
}

std::string av_err(int e) {
    char b[AV_ERROR_MAX_STRING_SIZE] = {0};
    av_strerror(e, b, sizeof(b));
    return b;
}

std::string zone_name(const Annotator::Zone& z) {
    return z.name.empty() ? "Zone " + std::to_string(z.label) : ascii(z.name);
}

}  // namespace

Annotator::Annotator(int cam, std::string dir, AVBufferRef* hw_device, PieceFn on_piece, FailFn on_fail, NameFn name_of)
    : cam_(cam), dir_(std::move(dir)), hw_(av_buffer_ref(hw_device)), on_piece_(std::move(on_piece)),
      on_fail_(std::move(on_fail)), name_of_(std::move(name_of)) {
    th_ = std::thread(&Annotator::work, this);
}

Annotator::~Annotator() {
    {
        std::lock_guard<std::mutex> g(m_);
        stop_ = true;
    }
    cv_.notify_all();
    if (th_.joinable()) th_.join();
    for (auto& p : frames_) av_frame_free(&p.f);
    av_buffer_unref(&pool_);
    av_buffer_unref(&hw_);
    for (int64_t k = std::max<int64_t>(0, piece_no_ - KEEP_FILES - 1); k < piece_no_; ++k)
        std::remove((dir_ + "/cam" + std::to_string(cam_) + ".d" + std::to_string(k) + ".fpv").c_str());
}

void Annotator::fail(const std::string& why) {
    if (failed_.exchange(true)) return;
    if (on_fail_) on_fail_(why);
}

void Annotator::set_zones(std::vector<Zone> zones) {
    std::lock_guard<std::mutex> g(m_);
    zones_ = std::move(zones);
}

void Annotator::push_frame(const AVFrame* f, int64_t seq, double t_arr, double fps, int matrix, cudaStream_t s) {
    if (failed_) return;
    if (!f->hw_frames_ctx ||
        reinterpret_cast<AVHWFramesContext*>(f->hw_frames_ctx->data)->sw_format != AV_PIX_FMT_NV12) {
        fail("the video is not 8-bit 4:2:0, which is all the drawing handles");
        return;
    }
    if (!pool_ || pool_w_ != f->width || pool_h_ != f->height) {       // first frame, or the camera changed its size
        av_buffer_unref(&pool_);                                       // frames still queued keep the old pool alive
        pool_ = av_hwframe_ctx_alloc(hw_);
        if (pool_) {
            auto* fc = reinterpret_cast<AVHWFramesContext*>(pool_->data);
            fc->format = AV_PIX_FMT_CUDA;
            fc->sw_format = AV_PIX_FMT_NV12;
            fc->width = f->width;
            fc->height = f->height;
            if (av_hwframe_ctx_init(pool_) < 0) av_buffer_unref(&pool_);
        }
        if (!pool_) {
            fail("no GPU memory for the copies of the video frames");
            return;
        }
        pool_w_ = f->width;
        pool_h_ = f->height;
    }
    AVFrame* c = av_frame_alloc();
    if (!c || av_hwframe_get_buffer(pool_, c, 0) < 0) {
        av_frame_free(&c);
        dropped_++;
        return;
    }
    const size_t wb = (size_t)((f->width + 1) & ~1);
    CK(cudaMemcpy2DAsync(c->data[0], (size_t)c->linesize[0], f->data[0], (size_t)f->linesize[0], (size_t)f->width,
                         (size_t)f->height, cudaMemcpyDeviceToDevice, s));
    CK(cudaMemcpy2DAsync(c->data[1], (size_t)c->linesize[1], f->data[1], (size_t)f->linesize[1], wb,
                         (size_t)(f->height + 1) / 2, cudaMemcpyDeviceToDevice, s));
    CK(cudaStreamSynchronize(s));       // the decoder may reuse `f` as soon as the caller asks for the next frame
    const size_t cap = std::min(QUEUE_MAX, std::max(QUEUE_MIN, (size_t)(fps * QUEUE_S)));
    {
        std::lock_guard<std::mutex> g(m_);
        if (seq <= last_pushed_) {      // the sender started its numbers again: what is kept for the old ones means
            boxes_.clear();             // nothing, and an old frame would wait for boxes that never come
            boxes_newest_ = -1;
            for (auto& p : frames_) av_frame_free(&p.f);
            frames_.clear();
            restarted_ = true;
        }
        last_pushed_ = seq;
        frames_.push_back(Pending{c, seq, t_arr, fps, matrix});
        while (frames_.size() > cap) {
            av_frame_free(&frames_.front().f);
            frames_.pop_front();
            dropped_++;
        }
    }
    cv_.notify_one();
}

void Annotator::push_boxes(int64_t seq, std::vector<AnnBox>&& boxes) {
    if (failed_) return;
    {
        std::lock_guard<std::mutex> g(m_);
        if (!boxes_.empty() && seq < boxes_.back().first) boxes_.clear();   // numbers started again (see push_frame)
        boxes_.emplace_back(seq, std::move(boxes));
        boxes_newest_ = seq;
        while (boxes_.size() > BOXES_KEPT) boxes_.pop_front();
    }
    cv_.notify_one();
}

void Annotator::work() {
    char name[32];
    std::snprintf(name, sizeof(name), "annotate%d", cam_);
    name_thread(name);
    CK(cudaStreamCreateWithFlags(&s_, cudaStreamNonBlocking));
    CK(cudaHostAlloc(reinterpret_cast<void**>(&seg_h_), sizeof(DrawSeg) * DRAW_SEGS, cudaHostAllocDefault));
    CK(cudaHostAlloc(reinterpret_cast<void**>(&tag_h_), sizeof(DrawTag) * DRAW_TAGS, cudaHostAllocDefault));
    CK(cudaMalloc(reinterpret_cast<void**>(&seg_d_), sizeof(DrawSeg) * DRAW_SEGS));
    CK(cudaMalloc(reinterpret_cast<void**>(&tag_d_), sizeof(DrawTag) * DRAW_TAGS));
    pkt_ = av_packet_alloc();
    for (;;) {
        Pending p{};
        bool have = false;
        std::vector<Zone> zones;
        {
            std::unique_lock<std::mutex> lk(m_);
            if (stop_) break;
            auto ready = [&] {
                if (restarted_) {
                    last_.clear();
                    restarted_ = false;
                }
                if (frames_.empty()) return false;
                const Pending& f = frames_.front();
                bool hit = false;
                while (!boxes_.empty() && boxes_.front().first <= f.seq) {      // last_: the newest boxes not after f
                    hit = boxes_.front().first == f.seq;
                    last_ = std::move(boxes_.front().second);
                    boxes_.pop_front();
                }
                // Its own boxes came. Or boxes of a later frame came, so none will come for this one and it goes out
                // with the boxes before it (last_). Or it waited long enough.
                return hit || boxes_newest_ > f.seq || now_s() - f.t > WAIT_S;
            };
            bool ok = ready();
            if (!ok) {
                cv_.wait_for(lk, std::chrono::milliseconds(IDLE_MS));
                if (stop_) break;
                ok = ready();
            }
            if (ok) {
                p = frames_.front();
                frames_.pop_front();
                have = true;
                zones = zones_;
            }
        }
        if (have) {
            if (!failed_) {
                draw(p, last_, zones);
                encode(p);
            }
            av_frame_free(&p.f);
        }
        const double now = now_s();
        if (!piece_.empty() && now - piece_t0_ >= PIECE_S) flush_piece();       // on time even when no frame comes
        if (now - t_said_ >= 10.0) {            // say it when frames were left out, at most every 10 s
            const int64_t d = dropped_;
            if (d > dropped_said_)
                std::fprintf(stderr, "[video] camera %d: %lld frames left out of the video with boxes in the last "
                             "%.0f s (their results or the encoder were late)\n", cam_, (long long)(d - dropped_said_),
                             t_said_ > 0 ? now - t_said_ : 10.0);
            dropped_said_ = d;
            t_said_ = now;
        }
    }
    stopping_ = true;
    close();
    av_packet_free(&pkt_);
    cudaFree(seg_d_);
    cudaFree(tag_d_);
    cudaFreeHost(seg_h_);
    cudaFreeHost(tag_h_);
    cudaStreamDestroy(s_);
}

// Zones first, boxes on top: outlines and name tags, in the colours the camera page uses.
void Annotator::draw(const Pending& p, const std::vector<AnnBox>& boxes, const std::vector<Zone>& zones) {
    const int w = p.f->width, h = p.f->height;
    const int sc = std::max(1, (int)std::lround(h / 360.0));                 // pixels per font dot: 2 at 720p
    const int thick = std::max(2, 2 * (int)std::lround(h / 720.0));          // line width: 2 at 720p
    const Yuv white = yuv_of(0xffffff, p.matrix), black = yuv_of(0x000000, p.matrix);
    int ns = 0, nt = 0, tag_w = 0;
    float max_len = 0;
    auto seg = [&](float x0, float y0, float x1, float y1, Yuv c) {
        if (ns >= DRAW_SEGS) return;
        seg_h_[ns++] = DrawSeg{x0, y0, x1, y1, c.y, c.u, c.v, (unsigned char)thick};
        max_len = std::max(max_len, std::max(std::fabs(x1 - x0), std::fabs(y1 - y0)));
    };
    auto tag = [&](std::string text, float x, float y, Yuv bg, Yuv fg) {
        if (nt >= DRAW_TAGS || text.empty()) return;
        if (text.size() > (size_t)TAG_CHARS) text.resize(TAG_CHARS);
        const int tw = draw_tag_w((int)text.size(), sc), th = draw_tag_h(sc);
        DrawTag& g = tag_h_[nt++];
        g = DrawTag{};
        g.x = std::max(0, std::min(w - tw, (int)x)) & ~1;
        g.y = std::max(0, std::min(h - th, (int)y)) & ~1;
        g.len = (int)text.size();
        g.scale = sc;
        g.by = bg.y; g.bu = bg.u; g.bv = bg.v;
        g.fy = fg.y; g.fu = fg.u; g.fv = fg.v;
        std::memcpy(g.text, text.data(), text.size());
        tag_w = std::max(tag_w, tw);
    };
    auto zone_colour = [&](int label) { return yuv_of(PALETTE[(unsigned)(label - 1) % 8], p.matrix); };
    for (const Zone& z : zones) {
        const int np = (int)z.pts.size() / 2;
        if (np < 3) continue;
        const Yuv c = zone_colour(z.label);
        float minx = 1, miny = 1;
        for (int i = 0, j = np - 1; i < np; j = i++) {
            seg(z.pts[2 * j] * w, z.pts[2 * j + 1] * h, z.pts[2 * i] * w, z.pts[2 * i + 1] * h, c);
            minx = std::min(minx, z.pts[2 * i]);
            miny = std::min(miny, z.pts[2 * i + 1]);
        }
        tag(zone_name(z), minx * w + 2 * sc, miny * h + 2 * sc, c, white);
    }
    for (const AnnBox& b : boxes) {
        const Zone* z = nullptr;
        if (b.zone > 0)
            for (const Zone& q : zones) if (q.label == b.zone) z = &q;
        const Yuv c = z ? zone_colour(z->label) : white;
        const float x1 = std::min((float)w, std::max(0.f, b.x1)), x2 = std::min((float)w, std::max(0.f, b.x2));
        const float y1 = std::min((float)h, std::max(0.f, b.y1)), y2 = std::min((float)h, std::max(0.f, b.y2));
        seg(x1, y1, x2, y1, c);
        seg(x1, y2, x2, y2, c);
        seg(x1, y1, x1, y2, c);
        seg(x2, y1, x2, y2, c);
        std::string who = !b.known ? "..." : b.label < 0 ? "Unknown" : ascii(name_of_ ? name_of_(b.label) : std::string());
        if (who.empty()) who = "Person " + std::to_string(b.label);
        if (b.known && b.score > 0.f) {     // how sure: the cosine similarity to the nearest stored face
            char sc[16];
            std::snprintf(sc, sizeof(sc), " %.2f", b.score);
            who += sc;
        }
        tag("#" + std::to_string(b.track) + " " + who + (z ? " - " + zone_name(*z) : std::string()), x1,
            y1 - draw_tag_h(sc) - 1, c, z ? white : black);
    }
    if (!ns && !nt) return;
    if (ns) CK(cudaMemcpyAsync(seg_d_, seg_h_, sizeof(DrawSeg) * ns, cudaMemcpyHostToDevice, s_));
    if (nt) CK(cudaMemcpyAsync(tag_d_, tag_h_, sizeof(DrawTag) * nt, cudaMemcpyHostToDevice, s_));
    launch_draw(reinterpret_cast<uint8_t*>(p.f->data[0]), p.f->linesize[0], reinterpret_cast<uint8_t*>(p.f->data[1]),
                p.f->linesize[1], w, h, seg_d_, ns, (int)std::min(max_len, 16384.f) + 1, tag_d_, nt, tag_w,
                draw_tag_h(sc), s_);
    CK(cudaStreamSynchronize(s_));      // in the picture before the encoder reads it, and before the lists are reused
}

// H.264 from the GPU's encoder: no B-frames, a key frame every second with its parameter sets, each frame out at once.
// FP_DRAW_PRESET (p1 fastest ... p7, default p1) and FP_DRAW_KBPS (default: by picture size and rate) tune it.
bool Annotator::open(const Pending& p) {
    const AVCodec* codec = avcodec_find_encoder_by_name("h264_nvenc");
    if (!codec) {
        fail("this build of FFmpeg has no h264_nvenc encoder");
        return false;
    }
    const int w = p.f->width, h = p.f->height;
    const double fps = p.fps >= 1.0 && p.fps <= 240.0 ? p.fps : 30.0;
    const char* preset = std::getenv("FP_DRAW_PRESET");
    const char* kbps = std::getenv("FP_DRAW_KBPS");
    int err = 0;
    for (int attempt = 0; attempt < 2 && !enc_; ++attempt) {
        AVCodecContext* c = avcodec_alloc_context3(codec);
        if (!c) {
            err = AVERROR(ENOMEM);
            break;
        }
        c->width = w;
        c->height = h;
        c->pix_fmt = AV_PIX_FMT_CUDA;
        c->sw_pix_fmt = AV_PIX_FMT_NV12;
        c->framerate = av_d2q(fps, 100000);
        c->time_base = av_inv_q(c->framerate);
        c->gop_size = std::max(1, (int)std::lround(fps));
        c->max_b_frames = 0;
        const double auto_bps = std::min(1.6e7, std::max(4e5, (double)w * h * fps * BITS_PER_PIXEL));
        c->bit_rate = kbps && std::atoi(kbps) > 0 ? (int64_t)std::atoi(kbps) * 1000 : (int64_t)auto_bps;
        c->rc_max_rate = c->bit_rate;
        c->rc_buffer_size = (int)std::min<int64_t>(c->bit_rate, 1 << 30);
        c->colorspace = p.matrix ? AVCOL_SPC_BT709 : AVCOL_SPC_SMPTE170M;
        c->color_range = AVCOL_RANGE_MPEG;
        c->hw_frames_ctx = av_buffer_ref(p.f->hw_frames_ctx);
        AVDictionary* o = nullptr;
        av_dict_set(&o, "delay", "0", 0);
        if (attempt == 0) {             // the second try leaves out what an older FFmpeg or driver may not know
            av_dict_set(&o, "preset", preset && *preset ? preset : "p1", 0);
            av_dict_set(&o, "tune", "ull", 0);
            av_dict_set(&o, "rc", "cbr", 0);
            av_dict_set(&o, "zerolatency", "1", 0);
            av_dict_set(&o, "forced-idr", "1", 0);
        }
        err = avcodec_open2(c, codec, &o);
        av_dict_free(&o);
        if (err == 0) enc_ = c;
        else avcodec_free_context(&c);
    }
    if (!enc_) {
        fail("the GPU video encoder did not open (" + av_err(err) + "): the driver's encode library is missing, "
             "or the GPU has no encoder session left");
        return false;
    }
    enc_w_ = w;
    enc_h_ = h;
    enc_fps_ = fps;
    n_in_ = 0;
    return true;
}

void Annotator::close() {
    if (enc_) {
        avcodec_send_frame(enc_, nullptr);      // whatever is still inside comes out
        take_packets();
    }
    flush_piece();
    avcodec_free_context(&enc_);
    sent_.clear();
}

bool Annotator::encode(Pending& p) {
    const double fps = p.fps >= 1.0 && p.fps <= 240.0 ? p.fps : 30.0;
    if (enc_ && (p.f->width != enc_w_ || p.f->height != enc_h_ || std::fabs(fps - enc_fps_) > 0.01)) close();
    if (!enc_ && !open(p)) return false;
    p.f->pts = n_in_++;
    p.f->pict_type = AV_PICTURE_TYPE_NONE;
    sent_.push_back(Sent{p.f->pts, p.seq, p.t});
    const int r = avcodec_send_frame(enc_, p.f);
    if (r < 0) {
        fail("the GPU video encoder refused a frame (" + av_err(r) + ")");
        return false;
    }
    take_packets();
    return true;
}

void Annotator::take_packets() {
    while (avcodec_receive_packet(enc_, pkt_) == 0) {
        Sent o{-1, -1, now_s()};
        while (!sent_.empty() && sent_.front().pts <= pkt_->pts) {
            o = sent_.front();
            sent_.pop_front();
        }
        Unit u{o.seq, o.t, (pkt_->flags & AV_PKT_FLAG_KEY) != 0,
               std::vector<uint8_t>(pkt_->data, pkt_->data + pkt_->size)};
        av_packet_unref(pkt_);
        const double now = now_s();
        // a file starts at every key frame (one a second); never more than 240 frames or 6 MB
        if (!piece_.empty() && (u.key || piece_.size() >= FPV_MAX_FRAMES || piece_bytes_ + u.data.size() > FPV_MAX_BYTES))
            flush_piece();
        if (piece_.empty()) piece_t0_ = now;
        piece_bytes_ += u.data.size();
        piece_.push_back(std::move(u));
    }
}

// One file per piece, in the layout of the camera's own video (write_fpv in decoder.cpp), with FPV_DRAWN in the
// codec byte: the boxes are in the picture. Files are <dir>/cam<cam>.d<k>.fpv.
void Annotator::flush_piece() {
    if (piece_.empty()) return;
    if (!stopping_) {                   // at the end nobody is told of a file any more, so none is written
        std::vector<FpvFrame> frames;
        frames.reserve(piece_.size());
        for (const Unit& u : piece_) frames.push_back(FpvFrame{u.seq, u.key, u.data.data(), u.data.size()});
        const std::string base = dir_ + "/cam" + std::to_string(cam_) + ".d";
        const std::string path = base + std::to_string(piece_no_) + ".fpv";
        const size_t bytes = write_fpv(path, cam_, 1 | FPV_DRAWN, enc_w_, enc_h_, enc_fps_, piece_[0].t, frames);
        if (bytes) {
            write_fails_ = 0;
            VideoPiece vp{path, piece_[0].seq, (int)piece_.size(), piece_[0].key, bytes};
            vp.drawn = true;
            if (on_piece_) on_piece_(vp);
        } else if (++write_fails_ >= WRITE_FAILS) {
            fail("the video files could not be written (is the folder for them full or gone?)");
        }
        if (piece_no_ >= KEEP_FILES) std::remove((base + std::to_string(piece_no_ - KEEP_FILES) + ".fpv").c_str());
        ++piece_no_;
    }
    piece_.clear();
    piece_bytes_ = 0;
}
