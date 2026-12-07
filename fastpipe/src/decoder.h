#pragma once
// Per-camera NVDEC decode (libavcodec "cuda" hwaccel) into a device frame ring.
#include <cuda_runtime.h>

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

extern "C" {
struct AVBufferRef;
struct AVFormatContext;
struct AVCodecContext;
struct AVPacket;
struct AVFrame;
}

// Device frame buffer for one camera (NV12, one pitched allocation per slot). Two policies:
//  latest : 4 slots; the scheduler always takes the newest frame and older ones are skipped (bounded delay,
//           frame rate degrades under overload)
//  fifo   : a buffer of buffer_s seconds; every due frame is processed in order. If processing falls more than
//           buffer_s behind, the oldest queued frame is evicted and counted as an overflow (real-time violation).
// A slot is pinned (refs > 0) from scheduling until the frame's last kernel has finished.
class FrameRing {
public:
    // zero_copy: slots hold references to FFmpeg's decoded CUDA frames (no device-to-device copy)
    void alloc(int w, int h, int slots, bool fifo, bool zero_copy);
    void free_all();
    int begin_write();                                   // slot to decode into, or -1 (drop)
    // publish; zero-copy rings take a reference to `src`, copy rings expect the data already in wy()/wuv()
    void end_write(int s, int64_t fid, double t_arr, double t_cap, AVFrame* src);
    int acquire_latest(int64_t after, int64_t& fid, double& t_arr, double& t_cap);   // latest policy
    int acquire_next(int64_t after, int64_t& fid, double& t_arr, double& t_cap);     // fifo: oldest queued frame
    // readiness without pinning: newest (latest) / oldest queued (fifo) frame id after `after`, and its capture time
    int64_t peek(int64_t after, double& t_cap);
    // Zero-copy rings: a camera changed its frame size. Queued frames are dropped; once no frame is being written
    // or used the ring takes the new size and this returns true. False = try again with the next frame.
    bool resize_if_idle(int w, int h);
    int queued();
    void release(int s);
    void addref(int s);
    const uint8_t* y(int s) const { return y_[s]; }
    const uint8_t* uv(int s) const { return uv_[s]; }
    int pitch(int s) const { return pitch_[s]; }
    uint8_t* wy(int s) { return y_[s]; }
    uint8_t* wuv(int s) { return uv_[s]; }
    int copy_pitch() const { return own_pitch_; }
    int w() const { return w_; }
    int h() const { return h_; }
    bool fifo() const { return fifo_; }
    bool zero_copy() const { return zero_copy_; }
    std::atomic<int64_t> dropped{0}, overflow{0}, arrived{0};

private:
    std::mutex m_;
    std::vector<uint8_t*> own_, y_, uv_;
    std::vector<int> pitch_;
    std::vector<AVFrame*> held_;
    std::vector<int> refs_;
    std::vector<char> writing_, queued_;
    std::vector<int64_t> fid_;
    std::vector<double> t_, tc_;
    int latest_ = -1;
    int own_pitch_ = 0, w_ = 0, h_ = 0;
    bool fifo_ = false, zero_copy_ = false;
};

// What a network camera is doing. Reported once per change (DecodedSink::on_camera).
struct CamStatus {
    enum State { Connecting, Online, Offline } state = Offline;
    int w = 0, h = 0;
    double fps = 0;
    std::string codec, detail;
};

// About one second of a network camera's video as it arrived (compressed), written to a file for whoever shows it.
struct VideoPiece {
    std::string path;
    int64_t first_seq = -1;     // frame number of its first frame (-1: that frame gave no result)
    int n = 0;                  // frames in it
    bool key = false;           // its first frame is a key frame: a decoder can start here
    size_t bytes = 0;
    bool drawn = false;         // the boxes are in the picture (annotate.cpp); false: the camera's own video
};

// One frame of a video piece, and the writer of the piece's file (the layout is above write_fpv in decoder.cpp).
// Both kinds of piece use it: a camera's own video (VideoDecoder) and video with the boxes drawn (Annotator).
struct FpvFrame {
    int64_t seq;                // frame number, -1: no result for it
    bool key;
    const uint8_t* data;        // Annex B
    size_t size;
};
constexpr size_t FPV_MAX_FRAMES = 240;          // a piece never holds more frames ...
constexpr size_t FPV_MAX_BYTES = 6u << 20;      // ... or more bytes than this
constexpr int FPV_DRAWN = 0x80;                 // codec byte: the boxes are in the picture
// Returns the size of the file, 0 when it could not be written (nothing is left behind then).
size_t write_fpv(const std::string& path, int cam, int codec, int w, int h, double fps, double t_first,
                 const std::vector<FpvFrame>& frames);

class VideoDecoder {
public:
    VideoDecoder(const std::string& path, AVBufferRef* hw_device);
    // Live camera: H.264 access units arrive on a pipe, each behind a 16-byte header
    // {u32 'FPAU', u32 bytes, u64 frame number}. The frame number travels through the decoder (packet pts), so every
    // result can be matched to the frame the sender kept.
    VideoDecoder(const std::string& pipe_path, AVBufferRef* hw_device, int w, int h, double fps);
    ~VideoDecoder();
    // Decode the next frame (loops at end of file). Returns the hardware frame (owned by the decoder).
    // Live: waits up to 100 ms for data and returns null if no complete frame arrived yet.
    AVFrame* next();
    bool live() const { return fd_ >= 0; }
    bool eof() const { return eof_ && !net_ && !url_changed_; }
    // Live camera read from a network address (rtsp://...) instead of its pipe; "" goes back to the pipe. Callable
    // from any thread; the next next() applies it. The decoder takes the stream's own codec, size and frame rate,
    // numbers the frames itself, and connects again by itself (1, 2, 4 ... 10 s apart) when the stream stops.
    // An address without "://" is a video file on this machine: it is read at its own frame rate and starts again
    // at its end. Only the "file" protocol and plain video containers are opened for it.
    void set_url(const std::string& url);
    void abort() { abort_ = true; }                 // a network read in progress returns at once (shutdown)
    bool take_status(CamStatus& out);               // true once after each change of a network camera's state
    // Video relay of a network camera: with it on, the compressed frames are also written, about a second at a time,
    // to <dir>/cam<cam>.<k>.fpv (format: see relay_flush in decoder.cpp). Each frame carries the number its result
    // has. The files are for a reader that deletes them; the decoder itself keeps only the newest four.
    void video_out(const std::string& dir, int cam) { vdir_ = dir; vcam_ = cam; }
    void set_relay(bool on) { relay_ = on && !vdir_.empty(); }       // callable from any thread
    bool take_piece(VideoPiece& out);               // true once per finished piece
    int64_t seq() const { return seq_; }            // live: frame number of the frame next() just returned
    double t_arrival() const { return t_arr_; }     // live: when that frame's last byte arrived
    double fps() const { return fps_; }
    int width() const { return w_; }
    int matrix() const { return matrix_; }
    int height() const { return h_; }

private:
    AVFormatContext* fmt_ = nullptr;
    AVCodecContext* cc_ = nullptr;
    AVPacket* pkt_ = nullptr;
    AVFrame* frame_ = nullptr;
    int stream_ = -1;
    double fps_ = 10;
    int w_ = 0, h_ = 0;
    int matrix_ = 0;
    // live source
    AVFrame* next_live();
    int fd_ = -1;
    bool eof_ = false, started_ = false;
    std::vector<uint8_t> buf_;
    size_t have_ = 0;
    int64_t seq_ = -1;
    double t_arr_ = 0;
    // live source read from a network address
    AVFrame* next_net();
    bool net_open();
    void net_close(const std::string& why);
    void set_status(CamStatus::State s, const std::string& detail);
    static int interrupt_cb(void* self);
    AVBufferRef* hw_ = nullptr;
    AVCodecContext* ncc_ = nullptr;     // decoder of the network stream (cc_ stays the pipe's H.264 decoder)
    std::mutex url_m_;
    std::string url_next_;              // set_url() argument not applied yet
    std::atomic<bool> url_changed_{false}, abort_{false};
    std::string url_, codec_;
    bool net_ = false, announced_ = false, st_new_ = false;
    CamStatus st_;
    double io_deadline_ = 0, t_retry_ = 0, retry_s_ = 1, t_first_ = 0;
    int64_t net_seq_ = -1;
    int since_open_ = 0, rejected_ = 0;
    // a video file as the source: paced by its own frame rate
    bool file_ = false;
    double file_t0_ = 0;
    int64_t file_n_ = 0;
    // frame rate measured on this address (0 = the stream's stated rate is used)
    double t_meas_ = 0, fps_fix_ = 0, m_prev_ = 0;
    int n_meas_ = 0;
    bool measured_ = false;
    // video relay
    struct RelayAU {
        int64_t id, seq;        // id: packet number (travels through the decoder as pts); seq: its frame's number
        bool key, done;         // done: its frame came out of the decoder, so seq is known
        double t;               // arrival time
        std::vector<uint8_t> data;
    };
    void relay_packet();                    // remember the packet just read
    void relay_frame();                     // the frame just decoded: its packet now has a frame number
    void relay_pump(bool all);              // move packets whose number is known into the piece, in stream order
    void relay_flush();                     // write the piece to its file
    void relay_drop();                      // forget what is not written yet
    std::string vdir_;
    int vcam_ = 0, vcodec_ = 0;             // vcodec_: 1 H.264, 2 H.265, 0 a codec that is not relayed
    std::atomic<bool> relay_{false};
    bool relaying_ = false;
    int64_t pkt_id_ = 0, piece_no_ = 0;
    std::deque<RelayAU> pend_;              // read but not in a piece yet, in stream (decode) order
    std::vector<RelayAU> piece_;
    size_t piece_bytes_ = 0;
    double piece_t0_ = 0;
    std::deque<VideoPiece> pieces_;         // written, not yet reported
};

struct CamSource;
struct DecodedSink {
    virtual void on_frame() = 0;   // wake-up hint for the scheduler
    virtual void on_camera(int /*cam*/, const CamStatus&) {}       // a network camera connected or dropped
    virtual void on_video(int /*cam*/, const VideoPiece&) {}       // a piece of a network camera's video is on disk
    // Every decoded frame of a live camera, on its decode thread, before the frame is queued or skipped as not due.
    // `s`: the stream this thread's decoder copies on.
    virtual void on_decoded(CamSource*, AVFrame*, cudaStream_t /*s*/) {}
    // A live camera's frames changed size or rate. True = the ring now has that size and the frame may be queued.
    virtual bool on_format(CamSource*, int /*w*/, int /*h*/, double /*fps*/) { return true; }
    virtual ~DecodedSink() = default;
};

// One camera = decoder + ring + real-time schedule
struct CamSource {
    int id = 0;
    double ratio = 1.0;      // analysis rate / stream rate (fifo: decimation at the decoder)
    std::unique_ptr<VideoDecoder> dec;
    FrameRing ring;
    double next_due = 0;      // capture time of the next frame (real-time schedule)
    double period = 0.1;
    double fps_set = 0;       // live: the frame rate period and ratio were last set for
    int64_t fid = -1;
};

// Pool of decoder threads; each thread serves its cameras in due-time order, at real-time pace.
class DecodePool {
public:
    DecodePool(std::vector<CamSource*> cams, int threads, DecodedSink* sink);
    ~DecodePool();
    void start(double t0);
    void stop();
    // One FFmpeg CUDA device per decoder thread: primary context + its own high-priority stream, so FFmpeg's
    // surface copies are not queued behind TensorRT kernels.
    static AVBufferRef* hw_device(int thread = 0);
    static cudaStream_t hw_stream(int thread = 0);

private:
    void loop(int t);
    std::vector<CamSource*> cams_;
    int nthreads_;
    DecodedSink* sink_;
    std::vector<std::thread> th_;
    std::atomic<bool> run_{false};
};
