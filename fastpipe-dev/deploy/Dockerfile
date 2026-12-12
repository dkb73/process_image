# syntax=docker/dockerfile:1
# fastpipe and its bridge in one image. Build from the project root:
#   docker build -f fastpipe-dev/deploy/Dockerfile -t fastpipe:local .
# Built and run on one GPU machine, with Docker's older builder: see "Tested and not tested" in docs/docker.md.
#
# The versions follow the machine the pipeline was measured on: Ubuntu 24.04, CUDA 12.6, TensorRT 10.16.
ARG CUDA_VERSION=12.6.3
ARG UBUNTU_VERSION=24.04
# The TensorRT packages in NVIDIA's apt repository, as in fastpipe/setup/wsl_trt_install.sh.
ARG TRT_VERSION=10.16.1.11-1+cuda12.9
# "base" holds the CUDA runtime library and nothing else. Use "runtime" if a library turns out to be missing.
ARG RUNTIME_FLAVOR=base
# Where TensorRT comes from when the container runs:
#   host     (default) the image holds no TensorRT, which keeps it small. The host's TensorRT folder is mounted at
#            /opt/tensorrt when the container starts (FP_TENSORRT_DIR for docker compose). It must be the same major
#            version the pipeline was compiled against (TRT_VERSION above), and built for a glibc no newer than this
#            image's.
#   bundled  the image carries its own TensorRT, about 3.5 GB of it, and needs nothing from the host.
ARG TENSORRT=host

# ------------------------------------------------------------------------------------------------ build stage
FROM nvidia/cuda:${CUDA_VERSION}-devel-ubuntu${UBUNTU_VERSION} AS build
ARG TRT_VERSION
ARG DEBIAN_FRONTEND=noninteractive
# NVIDIA's repository also carries builds for newer CUDA versions, which apt would prefer: pin the one we want.
RUN printf 'Package: libnvinfer* libnvonnxparsers*\nPin: version %s\nPin-Priority: 1001\n' "${TRT_VERSION}" \
      > /etc/apt/preferences.d/tensorrt \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential cmake pkg-config \
      libavformat-dev libavcodec-dev libavutil-dev \
      libnvinfer10 libnvinfer-headers-dev libnvinfer-safe-headers-dev \
 && rm -rf /var/lib/apt/lists/*
# CMake looks for libnvinfer.so. That name comes with libnvinfer-dev, which also unpacks 6 GB of static libraries;
# a link to the shared library is all the build needs.
RUN ln -s libnvinfer.so.10 /usr/lib/x86_64-linux-gnu/libnvinfer.so \
 && { test -e /usr/lib/x86_64-linux-gnu/libnvinfer.so || { echo "libnvinfer.so.10 is not where it was expected" >&2; exit 1; }; }
WORKDIR /src/fastpipe
COPY fastpipe/CMakeLists.txt ./
COPY fastpipe/src ./src
# Parallel compile jobs. Empty means one per CPU. Each CUDA file needs a few GB while it compiles: on a machine that is
# short of memory, build with --build-arg JOBS=2.
ARG JOBS=
RUN cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
 && cmake --build build -j "${JOBS:-$(nproc)}"

# ---------------------------------------------------------------------------------------------- runtime stage
# Holds: the CUDA runtime library, FFmpeg's decoder libraries, Python for the bridge, tini, the fastpipe binary, the
# bridge and its page. No compiler, no headers, no models, no engines (engines are tied to the GPU and the TensorRT
# version, so the entrypoint builds them on the machine that runs them).
# TensorRT (its libraries and trtexec) is in the image only with TENSORRT=bundled. With TENSORRT=host it is mounted.
FROM nvidia/cuda:${CUDA_VERSION}-${RUNTIME_FLAVOR}-ubuntu${UBUNTU_VERSION} AS runtime
ARG TRT_VERSION
ARG TENSORRT
ARG DEBIAN_FRONTEND=noninteractive
RUN case "${TENSORRT}" in host|bundled) ;; *) echo "TENSORRT must be host or bundled, not '${TENSORRT}'" >&2; exit 1;; esac \
 && printf 'Package: libnvinfer* libnvonnxparsers*\nPin: version %s\nPin-Priority: 1001\n' "${TRT_VERSION}" \
      > /etc/apt/preferences.d/tensorrt \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
      python3 python3-psycopg tini ffmpeg \
      libavformat60 libavcodec60 libavutil58 \
 && if [ "${TENSORRT}" = bundled ]; then \
      apt-get install -y --no-install-recommends libnvinfer10 libnvinfer-plugin10 libnvonnxparsers10 libnvinfer-bin \
      && test -x /usr/src/tensorrt/bin/trtexec; \
    fi \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /opt/tensorrt

# The service does not need root. The engines folder is the user's, so a new named volume mounted there is too.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin fastpipe \
 && mkdir -p /opt/fastpipe/engines /models /clips \
 && chown fastpipe:fastpipe /opt/fastpipe/engines

COPY --from=build /src/fastpipe/build/fastpipe /opt/fastpipe/build/fastpipe
COPY fastpipe/setup/build_engines.sh /opt/fastpipe/setup/build_engines.sh
COPY fastpipe/service/bridge.py fastpipe/service/presence.py fastpipe/service/faces.py fastpipe/service/index.html \
     fastpipe/service/enroll_photo.py \
     /opt/fastpipe/service/
# the parts of those four Python files: one folder each (a folder is copied by a line of its own)
COPY fastpipe/service/bridge_parts /opt/fastpipe/service/bridge_parts
COPY fastpipe/service/presence_parts /opt/fastpipe/service/presence_parts
COPY fastpipe/service/faces_parts /opt/fastpipe/service/faces_parts
COPY fastpipe/service/enroll_photo_parts /opt/fastpipe/service/enroll_photo_parts
# the operator dashboard at /dashboard/: static files the bridge serves
COPY fastpipe/service/dashboard /opt/fastpipe/service/dashboard
# the recorder, the person search and the migrations. With FP_RECORD_DB the bridge runs recorder.py itself; the person
# search and migrate.py are started from this image as programs of their own (python3 /opt/fastpipe/recorder/...)
COPY fastpipe/recorder /opt/fastpipe/recorder
COPY fastpipe-dev/deploy/entrypoint.sh fastpipe-dev/deploy/healthcheck.py /opt/fastpipe-deploy/
# A separate chmod, not COPY --chmod: that flag needs BuildKit, and this file should also build with Docker's older
# builder (the one a plain docker.io install has, without the buildx plugin).
RUN chmod 755 /opt/fastpipe/setup/build_engines.sh /opt/fastpipe-deploy/entrypoint.sh /opt/fastpipe-deploy/healthcheck.py

# Stop the build if the binary or trtexec would not find a library at run time. libcuda.so.1 is the driver's own
# library: the NVIDIA Container Toolkit adds it when the container starts, so it is expected to be absent here.
# With TENSORRT=host the TensorRT libraries are also expected to be absent here: they are mounted at run time.
RUN if [ "${TENSORRT}" = bundled ]; then \
      files="/opt/fastpipe/build/fastpipe /usr/src/tensorrt/bin/trtexec /usr/lib/x86_64-linux-gnu/libnvinfer.so.10"; skip="libcuda\.so\.1"; \
    else \
      files="/opt/fastpipe/build/fastpipe"; skip="libcuda\.so\.1|libnvinfer|libnvonnxparser"; \
    fi; \
    for f in $files; do \
      if ldd "$f" | grep "not found" | grep -v -E "$skip"; then \
        echo "$f: libraries missing; build with --build-arg RUNTIME_FLAVOR=runtime" >&2; exit 1; \
      fi; \
    done

# compute: CUDA and TensorRT. utility: nvidia-smi, used by /readyz. video: NVDEC (libnvcuvid), which the nvidia/cuda
# images leave out by default.
# /opt/tensorrt is where the host's TensorRT is mounted (lib/ and bin/trtexec). The folder is empty in the image, so
# having it on the library path does nothing when TensorRT is bundled.
ENV NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility,video \
    FP_TENSORRT_MODE=${TENSORRT} \
    FP_TENSORRT=/opt/tensorrt \
    LD_LIBRARY_PATH=/opt/tensorrt/lib:/usr/local/nvidia/lib:/usr/local/nvidia/lib64 \
    FP_HOST=0.0.0.0 \
    FP_PORT=8765 \
    FP_BIN=/opt/fastpipe/build/fastpipe \
    FP_ENGINES=/opt/fastpipe/engines \
    FP_MODELS=/models \
    FP_CLIPS=/clips

USER fastpipe
WORKDIR /opt/fastpipe
EXPOSE 8765
# start-period covers the first engine build, when nothing listens yet (about 5 minutes on the test machine).
HEALTHCHECK --interval=30s --timeout=10s --start-period=15m --retries=3 \
  CMD ["python3", "/opt/fastpipe-deploy/healthcheck.py"]
# tini is process 1: it passes SIGTERM on, so "docker stop" ends the bridge at once.
ENTRYPOINT ["/usr/bin/tini", "--", "/bin/bash", "/opt/fastpipe-deploy/entrypoint.sh"]
