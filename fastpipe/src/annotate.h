#pragma once
// Video that leaves with the boxes in the picture. One Annotator per camera somebody watches:
//   decode thread  -> push_frame: every decoded frame is copied (device to device) and queued
//   track thread   -> push_boxes: the boxes of a frame, as the result line of that frame has them
//   its own thread -> pairs each frame with its boxes, draws them on the copy (K9), encodes the copy with NVENC
//                     (libavcodec h264_nvenc) and writes the encoded frames to FPV1 files, about 0.2 s each
// The decoder's own frame is never drawn on: recognition cuts faces out of it.
#include <cuda_runtime.h>

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "decoder.h"
#include "kernels.cuh"

extern "C" {
struct AVBufferRef;
struct AVCodecContext;
struct AVFrame;
struct AVPacket;
}

struct AnnBox {
    float x1, y1, x2, y2;       // frame pixels
    unsigned track;
    int known;                  // 0: recognition has not looked at this face yet
    int label;                  // gallery row, -1: nobody known
    int zone;                   // zone label under the box, 0: none
    float score;                // similarity to the nearest stored face at the last recognition, 0: none
};

class Annotator {
public:
    struct Zone {
        int label;
        std::string name;               // "" = none given
        std::vector<float> pts;         // x0 y0 x1 y1 ... in 0..1 of the frame
    };
    using PieceFn = std::function<void(const VideoPiece&)>;
    using FailFn = std::function<void(const std::string&)>;
    using NameFn = std::function<std::string(int)>;        // the name of a gallery label, "" = none given

    Annotator(int cam, std::string dir, AVBufferRef* hw_device, PieceFn on_piece, FailFn on_fail, NameFn name_of);
    ~Annotator();
    // A decoded frame (NV12 in device memory). `s`: the stream the caller's decoder copies on. Never waits for the
    // encoder: when the queue is full the oldest waiting frame is dropped.
    void push_frame(const AVFrame* f, int64_t seq, double t_arr, double fps, int matrix, cudaStream_t s);
    void push_boxes(int64_t seq, std::vector<AnnBox>&& boxes);      // in rising order of seq
    void set_zones(std::vector<Zone> zones);
    bool failed() const { return failed_; }

private:
    struct Pending {
        AVFrame* f;
        int64_t seq;
        double t, fps;
        int matrix;
    };
    struct Sent { int64_t pts, seq; double t; };
    struct Unit {
        int64_t seq;
        double t;
        bool key;
        std::vector<uint8_t> data;
    };
    void work();
    bool open(const Pending& p);
    void close();
    void draw(const Pending& p, const std::vector<AnnBox>& boxes, const std::vector<Zone>& zones);
    bool encode(Pending& p);
    void take_packets();
    void flush_piece();
    void fail(const std::string& why);

    const int cam_;
    const std::string dir_;
    AVBufferRef* hw_ = nullptr;
    PieceFn on_piece_;
    FailFn on_fail_;
    NameFn name_of_;
    std::thread th_;
    std::mutex m_;
    std::condition_variable cv_;
    bool stop_ = false;
    std::atomic<bool> failed_{false};
    std::atomic<int64_t> dropped_{0};   // frames left out of the video: the queue was full, or no GPU memory
    bool restarted_ = false;            // the frame numbers started again: the worker forgets last_
    std::deque<Pending> frames_;                                    // copied, waiting for their boxes
    std::deque<std::pair<int64_t, std::vector<AnnBox>>> boxes_;     // by rising frame number
    int64_t boxes_newest_ = -1, last_pushed_ = -1;
    std::vector<Zone> zones_;
    // decode thread only: where the copies come from
    AVBufferRef* pool_ = nullptr;
    int pool_w_ = 0, pool_h_ = 0;
    // worker thread only
    std::vector<AnnBox> last_;          // the boxes of the newest frame at or before the one being drawn
    AVCodecContext* enc_ = nullptr;
    AVPacket* pkt_ = nullptr;
    int enc_w_ = 0, enc_h_ = 0;
    double enc_fps_ = 0;
    int64_t n_in_ = 0;
    std::deque<Sent> sent_;             // frames inside the encoder
    std::vector<Unit> piece_;
    size_t piece_bytes_ = 0;
    double piece_t0_ = 0;
    int64_t piece_no_ = 0;
    int write_fails_ = 0;               // files in a row that could not be written
    bool stopping_ = false;             // the end: what is still inside the encoder is not written any more
    int64_t dropped_said_ = 0;
    double t_said_ = 0;
    cudaStream_t s_{};
    DrawSeg* seg_h_ = nullptr;
    DrawSeg* seg_d_ = nullptr;
    DrawTag* tag_h_ = nullptr;
    DrawTag* tag_d_ = nullptr;
};
