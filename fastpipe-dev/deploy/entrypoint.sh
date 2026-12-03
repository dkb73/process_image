#!/bin/bash
# Container start: build the engines that are missing, then run the bridge.
#
# Engines are tied to the GPU model and the TensorRT version, so they are built here, on the machine that runs them,
# and kept in the engines volume. A later start finds them and goes straight to the bridge.
# If the build cannot be done (no GPU, no ONNX file, folder not writable) the bridge still starts: GET /readyz then
# answers 503 and names what is missing.
set -u
FP_HOME=${FP_HOME:-/opt/fastpipe}
export FP_BIN=${FP_BIN:-$FP_HOME/build/fastpipe}
export FP_ENGINES=${FP_ENGINES:-$FP_HOME/engines}
export FP_REC=${FP_REC:-rec_edgeface_s_fp16.plan}
FP_MODELS=${FP_MODELS:-/models}
BUILD_SCRIPT=${FP_BUILD_SCRIPT:-$FP_HOME/setup/build_engines.sh}
BRIDGE=${FP_BRIDGE:-/opt/fastpipe-dev/live/bridge.py}

say() { echo "[entrypoint] $*" >&2; }

# TensorRT: mounted from the host at $FP_TENSORRT (lib/ and bin/trtexec), or part of the image.
FP_TENSORRT=${FP_TENSORRT:-/opt/tensorrt}
if [ -x "$FP_TENSORRT/bin/trtexec" ]; then
  export TRTEXEC=$FP_TENSORRT/bin/trtexec
elif [ -x /usr/src/tensorrt/bin/trtexec ]; then
  export TRTEXEC=/usr/src/tensorrt/bin/trtexec
else
  export TRTEXEC=
fi
if lost=$(ldd "$FP_BIN" 2>/dev/null | awk '/not found/ {print $1}' | grep -v '^libcuda\.so' | tr '\n' ' ') && [ -n "$lost" ]; then
  say "fastpipe cannot start: these libraries are not in the container: $lost"
  if [ "${FP_TENSORRT_MODE:-host}" = host ]; then
    say "This image has no TensorRT of its own. Mount the host's TensorRT folder at $FP_TENSORRT:"
    say "  docker run ... -v /path/on/host:$FP_TENSORRT:ro      (docker compose: set FP_TENSORRT_DIR)"
    say "The folder must hold lib/libnvinfer.so.10 and bin/trtexec. host_tensorrt.sh makes one from an apt install."
  fi
fi

det=det_r384_fp16          # the detector engine the bridge uses
rec=${FP_REC%.plan}        # the recogniser engine, without .plan

missing() { [ ! -s "$FP_ENGINES/$det.plan" ] || [ ! -s "$FP_ENGINES/$rec.plan" ] || [ ! -s "$FP_ENGINES/$rec.thr" ]; }

gpu_visible() {
  local t; t=$(command -v timeout || true)       # a hung nvidia-smi must not hold up the start
  ${t:+"$t" 10} nvidia-smi -L >/dev/null 2>&1
}

if missing; then
  if [ -z "$TRTEXEC" ]; then
    say "engines are missing and there is no trtexec to build them with: nothing can be built."
    say "Mount the host's TensorRT at $FP_TENSORRT (see above), or build the image with TENSORRT=bundled."
  elif ! gpu_visible; then
    say "engines are missing and nvidia-smi sees no GPU: nothing can be built."
    say "Start the container with GPU access (NVIDIA Container Toolkit; see docs/docker.md)."
  elif ! mkdir -p "$FP_ENGINES" 2>/dev/null || [ ! -w "$FP_ENGINES" ]; then
    say "engines are missing and $FP_ENGINES is not writable by uid $(id -u): nothing can be built."
  else
    # build_engines.sh builds an engine for every ONNX file in its model folder. Give it a folder that links to the
    # files this service needs and does not have yet, so that a first start builds two engines and not all of them.
    # Engine name to ONNX name: det_r384_fp16 <- det_r384.onnx, rec_x_fp16 <- rec_x.onnx, rec_x_int8 <- rec_x_int8.onnx.
    links=$(mktemp -d)
    todo=0
    for name in "$det" "$rec"; do
      onnx=${name%_fp16}.onnx
      if [ -s "$FP_ENGINES/$name.plan" ]; then
        continue
      elif [ -f "$FP_MODELS/$onnx" ]; then
        ln -s "$FP_MODELS/$onnx" "$links/$onnx"
        todo=1
      else
        say "cannot build $name.plan: $FP_MODELS/$onnx is not there"
      fi
    done
    # an engine without its .thr file: the build script writes the file for the engines it knows
    [ -s "$FP_ENGINES/$rec.plan" ] && [ ! -s "$FP_ENGINES/$rec.thr" ] && todo=1
    if [ "$todo" = 1 ]; then
      say "building the missing engines into $FP_ENGINES. This takes minutes; the port opens when it is done."
      say "('skip' lines are engines that are already there or that this service does not use.)"
      if MODELS="$links" ENGINES="$FP_ENGINES" bash "$BUILD_SCRIPT"; then
        say "engine build finished"
      else
        say "engine build failed: see the lines above and the .log files in $FP_ENGINES"
      fi
    fi
    rm -rf "$links"
  fi
  if missing; then
    say "still missing. Starting the bridge anyway: GET /readyz names the file."
    [ -s "$FP_ENGINES/$rec.plan" ] && [ ! -s "$FP_ENGINES/$rec.thr" ] &&
      say "$rec.thr is not written for engines build_engines.sh does not know: put match_thr and unknown_thr in it."
  fi
fi

exec python3 "$BRIDGE"
