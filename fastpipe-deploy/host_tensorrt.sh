#!/bin/bash
# Put the host's TensorRT in one folder that can be mounted into the container: <folder>/lib and <folder>/bin/trtexec.
#
#   sudo ./host_tensorrt.sh [/opt/tensorrt]
#
# For a TensorRT installed from NVIDIA's apt packages, whose files sit among the system libraries. A TensorRT unpacked
# from NVIDIA's tar file already is such a folder: point FP_TENSORRT_DIR at it and skip this script.
# The files are hard links where the folder is on the same disk (no extra space), copies otherwise.
# Run it again after TensorRT is upgraded: an upgrade replaces the files, and the links keep the old ones.
set -e
D=${1:-/opt/tensorrt}
L=${TRT_LIBDIR:-/usr/lib/x86_64-linux-gnu}
[ -e "$L/libnvinfer.so.10" ] || { echo "no TensorRT 10 in $L (set TRT_LIBDIR if it is elsewhere)" >&2; exit 1; }
T=$(command -v trtexec || echo /usr/src/tensorrt/bin/trtexec)
T=$(readlink -f "$T")
[ -x "$T" ] || { echo "trtexec not found (apt package libnvinfer-bin)" >&2; exit 1; }
mkdir -p "$D/lib" "$D/bin"
rm -f "$D"/lib/libnvinfer*.so* "$D"/lib/libnvonnxparser*.so* "$D/bin/trtexec"
for f in "$L"/libnvinfer*.so* "$L"/libnvonnxparser*.so*; do
  if [ -L "$f" ]; then cp -P "$f" "$D/lib/"; else ln "$f" "$D/lib/" 2>/dev/null || cp -p "$f" "$D/lib/"; fi
done
ln "$T" "$D/bin/trtexec" 2>/dev/null || cp -p "$T" "$D/bin/trtexec"
v=$(readlink -f "$D/lib/libnvinfer.so.10"); v=${v##*.so.}
echo "TensorRT $v in $D: $(ls "$D/lib" | wc -l) library files, $(du -shL "$D" | cut -f1)"
echo "For docker compose:  FP_TENSORRT_DIR=$D"
echo "For docker run:      -v $D:/opt/tensorrt:ro"
