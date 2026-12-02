---
name: laptop-wsl-crashes
description: Why WSL on the test laptop gets killed (full C: drive, paging file cannot grow) and how to work on it safely
metadata:
  type: project
---

The test laptop (Windows 11, RTX 3060, WSL2 Ubuntu 24.04) kills WSL with a kernel panic "Fatal machine check,
Processor context corrupt, Bank 0: b200000080060001" under load. 8 such panics were on record by 2026-12-03 (Nov 23,
Nov 25, Dec 2), in `%LOCALAPPDATA%\Temp\wsl-crashes\kernel-panic-*.txt` on the laptop.

**Why:** measured on 2026-12-03: its C: drive had 0.0 to 1.9 GB free, so Windows could not grow the paging file;
commit was 21.5 of 23 GB when WSL's file cache reached 7.4 GB. Dropping the Linux cache gave Windows 7 GB back in 30 s.
The same panic is microsoft/WSL issue 13258 (fixed there by letting the paging file grow). Earlier I had blamed
"host memory at 64 cameras" and then "WSL idle shutdown"; both were incomplete. Not proven beyond this evidence.

**How to apply:**
- Before heavy disk or memory work in WSL (docker pull/build, engine builds, many cameras), run a guard:
  `while true; do sync; echo 1 > /proc/sys/vm/drop_caches; sleep 3; done`, and compile with few jobs (`JOBS=2`).
- Start long jobs with `systemd-run --unit=<name> --collect bash <script>` (a process started from a `wsl.exe` session
  dies with that session) and keep one ssh session attached with `wsl ... sleep 3000`, or WSL shuts down.
- The real fix is the user's: free space on C: or add a paging file on D: (318 GB free). I have not changed any
  Windows or `.wslconfig` setting; ask before doing so.
- The laptop's address changes between sessions. Find it by its pinned ssh host key
  (`fastpipe-dev/live/laptop_known_hosts`) with `ssh-keyscan` over the subnet; never accept a different key.
- Docker in that WSL: Engine 29.1.3 without buildx or compose plugins (legacy builder only), NVIDIA Container Toolkit
  1.19.0, host TensorRT 10.16.1 gathered in `/opt/tensorrt` for mounting.
