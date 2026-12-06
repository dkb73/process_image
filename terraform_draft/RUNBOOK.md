# GPU VM runbook

One Spot Ubuntu 24.04 VM, one GPU, one data disk, SSH only. Terraform does not build the container.
After apply, this repository goes on the data disk and
`terraform_draft/terraform/scripts/run-fastpipe-e2e.sh` installs TensorRT, builds `fastpipe:local`,
starts Compose, and waits for `http://127.0.0.1:8765/readyz`.

Port 8765 is not open on the internet. The page is reached through an SSH tunnel.

**Not run on GCP again after `terraform_draft` moved into this repository** (7 December 2026).
The last cloud run, on 6 December 2026, used this folder as a sibling of the repository.
The paths below are the tree as it is now. The ifs are the failures from that run.

`PROJECT` and `ZONE` below mean the values in `terraform.tfvars`. The example name is
`fastpipe-gpu-1` in `asia-south1-b`. Do not commit `terraform.tfvars`, `*.tfstate`, or `.terraform/`.

PostgreSQL and the recorder are out of scope. Do not use a webcam.

## Where things are

| Where | Path |
|---|---|
| Terraform, on the laptop | `terraform_draft/terraform` inside this repository. Not the parent `terraform_draft`, and not the repository root |
| This repository on the VM | `/mnt/fastpipe-data/workspace/process_image` |
| End-to-end script | `terraform_draft/terraform/scripts/run-fastpipe-e2e.sh` inside that checkout |
| Models, TensorRT, engines, clips | `/mnt/fastpipe-data/models`, `tensorrt`, `engines`, `clips` |
| Bootstrap log | `/var/log/fastpipe-bootstrap.log` |
| Bootstrap marker | `/var/lib/fastpipe-bootstrap-done` |
| Script log if you background it | `/tmp/run-fastpipe-e2e.log` |

`REPO` in the script defaults to `/mnt/fastpipe-data/workspace/process_image`. Set `REPO` only if the checkout is somewhere else. The checkout must contain `fastpipe-dev/deploy/`.

## 1. Apply (laptop)

Terraform 1.5 or newer (1.17 has been used), `gcloud` authenticated, Compute Engine API, billing, and GPU quota in the zone. OS Login has to be granted for the account `gcloud` uses.

```bash
cd terraform_draft/terraform
cp terraform.tfvars.example terraform.tfvars
```

Set `project_id`. Set `ssh_allowed_cidr` to your current public address with `/32`. Do not leave `0.0.0.0/0`.

```bash
terraform init
terraform plan
terraform apply
```

Plan should be three resources: the data disk (`fastpipe-gpu-1-data`), the Spot instance, and the SSH firewall (`fastpipe-gpu-1-allow-ssh`). Port 22 only. Type `yes`.

`terraform output` is empty if you are not in `terraform_draft/terraform`.

### Zone and GPU

| Situation | What to do |
|---|---|
| Default | Spot T4, `n1-standard-8`, `asia-south1-b`. `asia-south1-a` is the other T4 zone |
| Spot T4 stock empty in `b` | Set `zone = "asia-south1-a"` in `terraform.tfvars`. If a VM already exists, `terraform destroy`, then `apply` |
| You set `asia-south1-c` with the default T4 | `variables.tf` rejects it. That zone is L4 only |
| You want an L4 | `zone = "asia-south1-c"`, `machine_type = "g2-standard-8"`, `gpu_type = "nvidia-l4"`. The comments in `terraform.tfvars.example` show this. `CMakeLists.txt` builds compute 7.5 and 8.6, so T4 and L4 both match the binary |

If Google preempts the Spot VM, the VM stops. The disks keep billing until `terraform destroy`.

## 2. Driver and disk (SSH)

```bash
terraform output -raw ssh_command
```

On the VM:

```bash
sudo tail -50 /var/log/fastpipe-bootstrap.log
nvidia-smi
df -h /mnt/fastpipe-data
```

You want `HTTPS OK` lines, a GPU name from `nvidia-smi` (Tesla T4 on the default), and the data disk mounted. On the 6 December run the bootstrap took about four minutes and `nvidia-smi` showed the T4 on the eighth poll.

**`Bootstrap complete` is not enough.** That line is written after the disk, Docker, and the driver attempt. If `nvidia-smi` is missing, the GPU pipeline cannot run.

Ifs:

- You do not need a new SSH session to re-read the log. `sudo tail -50 /var/log/fastpipe-bootstrap.log` again, or `tail -f` while startup is still running. After a reboot, reconnect. An old scrollback can still show a failed run from before the reboot.
- The startup script reboots once if `nvidia-smi` is still missing (`/var/lib/fastpipe-gpu-rebooted`). SSH will drop. Wait, connect again, and check `nvidia-smi`. It does not reboot a second time.
- If it is still missing after that reboot, the log says to run, on the VM: `sudo python3 /tmp/cuda_installer.pyz install_driver --installation-mode=binary --installation-branch=lts`. The mode has to be `binary`. `repo` is the wrong mode for this LTS install. Repeat until `nvidia-smi` prints the GPU. The same command is what you run by hand if the log already says `FATAL`.
- A `404` from `https://developer.download.nvidia.com/` by itself is not a firewall block. That URL has no page. The probes that matter are GitHub and the CUDA keyring deb named in the bootstrap log.
- Plink **host key mismatch** on the first SSH after a destroy and a new apply: the address was reused. Accept the new key. This is not an application failure.
- `gcloud` SSH from a long command sometimes times out. Run the copy from your own terminal and retry. It is not an application bug.

Outbound TCP 443 has to work. The script checks GitHub and the NVIDIA keyring URL before it downloads anything. The default VPC allows that egress. If the check fails, fix routing or the VPC firewall. Do not block 443. Stage `[1/5]` exits if either check fails.

## 3. Copy this repository (laptop, not inside SSH)

Apply and destroy stay on the laptop. The VM needs the checkout so the script can see `fastpipe-dev/deploy` and `fastpipe/setup`. The script is inside the checkout. Do not keep a second copy of it under `/mnt/fastpipe-data/scripts`; that path was the old layout, when this folder sat beside the repository.

Leave out `.git`, Terraform state, `terraform.tfvars`, and `.terraform/`. State on the VM is useless and must not be in the tarball.

Create the tarball from the **parent** of this repository, so the archive contains a `process_image/` directory. Extracting that into `/mnt/fastpipe-data/workspace` produces `/mnt/fastpipe-data/workspace/process_image`. If you tar from inside the repository, the extract path will be wrong and the script will not find `fastpipe-dev/deploy`.

Use Windows Terminal for a large upload. A terminal that restarts mid-copy kills the transfer.

```powershell
cd <parent of this repository>
tar --exclude=process_image/.git --exclude=process_image/metrics --exclude=process_image/terraform_draft/terraform/.terraform --exclude=process_image/terraform_draft/terraform/terraform.tfvars --exclude=process_image/terraform_draft/terraform/*.tfstate --exclude=process_image/terraform_draft/terraform/*.tfstate.* --exclude=process_image/terraform_draft/*.tfstate -cf $env:TEMP\fastpipe-sync-slim.tar process_image

gcloud compute ssh fastpipe-gpu-1 --zone=ZONE --project=PROJECT --command "sudo chmod 0777 /mnt/fastpipe-data/workspace"

gcloud compute scp $env:TEMP\fastpipe-sync-slim.tar fastpipe-gpu-1:/tmp/fastpipe-sync-slim.tar --zone=ZONE --project=PROJECT

gcloud compute ssh fastpipe-gpu-1 --zone=ZONE --project=PROJECT --command "rm -rf /mnt/fastpipe-data/workspace/process_image && mkdir -p /mnt/fastpipe-data/workspace && tar -xf /tmp/fastpipe-sync-slim.tar -C /mnt/fastpipe-data/workspace && rm /tmp/fastpipe-sync-slim.tar"
```

OS Login users are not `ubuntu`. Bootstrap does `chmod 0777` on `workspace/` and `clips/` so `gcloud scp` can write there. If you still get `permission denied`, run that `chmod` again. For a clip, you can also `scp` to `/tmp` and `sudo mv` it into `clips/`.

If `scp` stops partway, delete the broken tree before retrying: `rm -rf /mnt/fastpipe-data/workspace/process_image`.

Check both files exist before the next step:

```bash
ls /mnt/fastpipe-data/workspace/process_image/fastpipe-dev/models/det_r384.onnx
ls /mnt/fastpipe-data/workspace/process_image/terraform_draft/terraform/scripts/run-fastpipe-e2e.sh
```

`det_r384.onnx` is in git. The recogniser is not. The script downloads it (about 14 MB) from GitHub. If the detector file is missing and `FP_DET_URL` is empty, the script exits.

A `git clone` straight to `/mnt/fastpipe-data/workspace/process_image` is the other way. The 6 December run used the tarball.

## 4. Build and start (on the VM, as root)

```bash
sudo bash /mnt/fastpipe-data/workspace/process_image/terraform_draft/terraform/scripts/run-fastpipe-e2e.sh
```

To keep the SSH session free:

```bash
sudo bash /mnt/fastpipe-data/workspace/process_image/terraform_draft/terraform/scripts/run-fastpipe-e2e.sh > /tmp/run-fastpipe-e2e.log 2>&1 &
tail -f /tmp/run-fastpipe-e2e.log
```

The first run is the long one: TensorRT apt, then the image build (often 30 minutes or more), then the first engine build inside the container. On 6 December, polls every two minutes reached `readyz=200` about half an hour after the script started. The script's own wait for `/readyz` is a separate 15 minute budget and, that day, returned 200 after 435 seconds once the container was up. Success is the line `/readyz returned 200` and then `done`.

Stages:

1. `[1/5]` — `HTTPS OK` twice, copy `det_r384.onnx`, download EdgeFace-S.
2. `[2/5]` — CUDA keyring and TensorRT 10, then `host_tensorrt.sh` into `/mnt/fastpipe-data/tensorrt`.
3. `[3/5]` — `chown 10001:10001` on the engines directory.
4. `[4/5]` — `docker build`. The layer log is the progress. `JOBS` defaults to 2, which is what fits `n1-standard-8`.
5. `[5/5]` — Compose up, then a bar until `/readyz` is 200 or 15 minutes pass.

Ifs:

- While stages 1–4 run, `curl` of `/readyz` is `000`. That is normal. Do not treat it as failure.
- Duplicate apt repository warnings during the TensorRT install were harmless on the 6 December run.
- `set: invalid option` or `$'do\r'` means a shell script still has Windows CRLF. The e2e script strips CR from `*.sh` under the repo before it installs TensorRT. If the failure is in the e2e script itself, on the VM: `sudo sed -i 's/\r$//' /mnt/fastpipe-data/workspace/process_image/terraform_draft/terraform/scripts/run-fastpipe-e2e.sh` and run it again.
- From PowerShell, do not put `||` inside the remote command string. PowerShell parses it. Keep the remote command as bash only. A laptop poll that embeds `|| echo 000` fails before it reaches the VM.
- `SKIP_TRT_INSTALL=1` when `/mnt/fastpipe-data/tensorrt/lib/libnvinfer.so.10` is already there and you only need a rebuild or a start. `SKIP_BUILD=1` when `fastpipe:local` already exists. `SKIP_UP=1` to stop before Compose. `FP_SELFCHECK` defaults to 1 (loads engines at start, about 7 extra seconds).
- `WARN: libnvcuvid not on the host` means H.264 NVDEC can fail. Browser-pushed video can still work. Do not block the smoke test on that warning.
- `CUDA lazy loading is not enabled` from TensorRT is a warning. `fastpipe` sets `CUDA_MODULE_LOADING=EAGER` for CUDA graphs. Ignore it for this smoke test.
- If `/readyz` is still not 200 after 15 minutes, the script prints the last HTTP code and the last 80 lines of Compose logs, then exits 1. Read those before running the whole script again.
- `nvidia-smi failed` from the script means go back to step 2. Do not start the build.

## 5. Tunnel (laptop)

Leave this window open. Closing it closes the page.

```bash
cd terraform_draft/terraform
terraform output -raw fastpipe_tunnel_command
```

Run that command as printed.

On Windows, `gcloud` uses PuTTY/plink. `gcloud compute ssh -- -N -L 8765:127.0.0.1:8765` does **not** forward the port. The output uses `--ssh-flag` twice, which does:

```powershell
gcloud compute ssh fastpipe-gpu-1 --zone=ZONE --project=PROJECT --ssh-flag="-N" --ssh-flag="-L 8765:127.0.0.1:8765"
```

Second terminal, on the laptop. Use `curl.exe`. PowerShell's `curl` is an alias and will not print the code the same way.

```powershell
curl.exe -s -o NUL -w "%{http_code}" http://127.0.0.1:8765/readyz
```

| Laptop `curl` | Meaning |
|---|---|
| `200` | Tunnel is up and the service is ready |
| `000` | Tunnel is not up, or nothing is listening. Check the tunnel window before blaming the container |
| VM `curl http://127.0.0.1:8765/readyz` is `200` and the laptop is `000` | The service is fine. The tunnel is the problem |

## 6. Video in Chrome

Chrome only. `http://localhost:8765` while the tunnel is open.

Do **not** use the webcam. Do **not** click **Allow cameras**. That path calls `getUserMedia`. If a permission popup appears, choose Never allow, or press Escape. The test is a stored H.264 file.

Use H.264 `.mp4`. HEVC and an iPhone `.mov` will not do unless you convert them first.

### Clip on the VM (the path that was reliable)

Upload your file. The literal text `D:\path\to\...` is not a path. Use a real file.

```powershell
gcloud compute scp "D:\Videos\your-clip.mp4" fastpipe-gpu-1:/mnt/fastpipe-data/clips/your-clip.mp4 --zone=ZONE --project=PROJECT
```

`permission denied` on `clips`: `sudo chmod 0777 /mnt/fastpipe-data/clips`, or upload to `/tmp` and `sudo mv` it into `clips/`.

Chrome → `http://localhost:8765` → Camera 1 → the dropdown entry **Test clip:** and your file name. `GET /clips` is how that list is filled. Wait until you **see the clip moving** in the pane (about 1–3 seconds). Then **Start pipeline**.

### File on the laptop

Camera 1 → **Video file from this Mac…** (the label says Mac; it is the file picker) → an H.264 `.mp4`. Wait until the pane is **not black**. Then **Start pipeline**.

### What the page is actually doing

The `<video>` element is hidden (`opacity: 0`, a few pixels). The picture you see is a canvas `drawImage` of that video, on `requestAnimationFrame`. WebSocket messages stay empty until Start. That is normal. Frames are sent only after Start.

Ifs from the 6 December Chrome session:

- Clicks near the top bar hit **Faces are** or **Allow cameras**, not **Start pipeline**. The status has to change to **Starting GPU pipeline…** and then **Running**. If it does not, the click missed the button.
- Starting before the pane is moving produces `sent 0 fps` with a live preview or a black pane. The tunnel can be fine (`readyz` 200, badge Connected) and the GPU idle, because the browser never handed a frame to the encoder.
- On Windows Chrome, `requestVideoFrameCallback` often never runs for this hidden video, because that callback follows frames presented for composition. `captureStream` plus `MediaStreamTrackProcessor` on a file also often yields no frames, and the page then does not fall back, so the canvas stays black. The page samples the file in the same animation loop that paints the canvas (`sampleClip` in `fastpipe/service/index.html`). That is the fix on this branch. On 6 December, after that page was loaded, Chrome showed about `sent 28 fps`, `results 13 fps`, `GPU 7 ms`, with face boxes, and the bridge log showed `browser video` frames.
- If you replace `index.html` in a container that is already running (`docker cp` into `fastpipe-fastpipe-1:/opt/fastpipe/service/index.html`), you do not need to restart the container. The file is read per request. Reload with a new query (`http://localhost:8765/?v=2`, then `?v=3`) or Chrome keeps the old page. A `docker cp` is lost when the container is recreated. A rebuilt image is what keeps the file.
- A black pane after Start, with `sent 0 fps`, is a browser encode problem, not a tunnel problem. Use a Test clip and H.264, and wait for motion first.
- First boxes are about 6–10 seconds after a real start, not instant.

## 7. Optional check on the VM, without Chrome

`fastpipe-dev/live/test/test_client.mjs` can push annex-B H.264 at `ws://127.0.0.1:8765/ws`. Two failures on 6 December, both before the GPU was involved:

- `ffmpeg -c:v copy` produced annex-B with no access-unit delimiters, so the client saw 0 access units. Re-encode: `ffmpeg -vf scale=1280:720 -c:v libx264 -x264-params aud=1:keyint=30 -f h264`.
- Node 18 has no global `WebSocket`. Node 21 or newer does. Node 22 was used.

That run then returned result frames (about 1.86 boxes per frame, GPU about 5 ms). This does not replace the Chrome test. It only proves the GPU path when the browser is the thing that is stuck.

## 8. Tear down (laptop)

```bash
cd terraform_draft/terraform
terraform destroy
```

Confirm the instance, the data disk, and the SSH firewall are gone. Names follow `instance_name` in your tfvars. With the example name that is `fastpipe-gpu-1`, `fastpipe-gpu-1-data`, and `fastpipe-gpu-1-allow-ssh`. Spot disks keep billing until this finishes.

## Symptom index

| What you see | What it is |
|---|---|
| `terraform output` prints nothing | Wrong directory. `cd terraform_draft/terraform` |
| Apply in `asia-south1-c` rejected | T4 is not offered there. Use `a` or `b`, or switch the GPU to L4 |
| `Bootstrap complete`, `nvidia-smi` missing | Driver not finished. One reboot is automatic. Then the `binary` installer by hand |
| NVIDIA site root returns 404 | Not a firewall failure. Read the `HTTPS OK` / `WARN` lines for the real URLs |
| `readyz=000` during `[1/5]`–`[4/5]` | Container is not up yet |
| `set: invalid option` or `$'do\r'` | CRLF in a shell script |
| PowerShell poll fails before SSH | `\|\|` in the remote string. Keep the remote command as bash |
| Laptop `readyz` is `000`, VM is `200` | Tunnel down, or Windows `gcloud ssh -- -L` (plink drops it). Use `--ssh-flag` |
| Page Connected, `sent 0 fps`, preview moving or black | Browser sent no frames. Wait for motion, H.264, Test clip. Do not use the webcam |
| `permission denied` on `workspace` or `clips` | `sudo chmod 0777` that directory, or copy via `/tmp` |
| Host key mismatch after a new apply | Address reused. Accept the new key |
| `libnvcuvid` warning | NVDEC may fail. Browser push can still work |
| `CUDA lazy loading is not enabled` | TensorRT warning. Ignore for this test |
