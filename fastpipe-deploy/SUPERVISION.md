# Supervision and monitoring for the fastpipe service

Researched on 2 December 2026 from official docs, release notes and licence files.
Versions seen: Docker Engine 29.10.1, Podman 6.2 (Ubuntu 24.04 ships 4.9.3), systemd 262 (Ubuntu 24.04 ships 255), NVIDIA Container Toolkit 1.20.2.
Nothing in this file was run on a GPU machine. Items I could not confirm are marked "not verified" or "inference".

## 1. Recommendation

**Primary: systemd, with the container defined in one Podman Quadlet file.**
One file gives start at boot, restart on crash, kill-and-restart when `/readyz` keeps failing, growing delays between restarts, and a stop with an alert hook after too many attempts.
Nothing extra runs on the GPU machine: systemd is already there and Podman has no daemon.
The cost is a one-time move from Docker to Podman, so the image must be re-tested once for GPU and NVDEC access.

**Fallback: Docker Engine with Compose (`restart: unless-stopped` plus `healthcheck`) and an autoheal sidecar.**
Use it where Docker has to stay. Docker alone never restarts an unhealthy container; autoheal adds that by polling the Docker socket.
It has no give-up limit, and the restart record is split between `docker inspect` and the autoheal log.
On Windows, install Docker Engine inside WSL2 instead of Docker Desktop.

**Monitoring: journald plus Beszel.**
journald already holds the logs and the restart record.
One Beszel agent per GPU machine and one hub cover up/down, CPU, memory, disk, GPU utilisation, GPU memory, temperature and power, container and systemd service state, an HTTP probe of `/readyz`, and alerts.
Add Prometheus and Grafana only when there are many sites or you need your own application metrics.

What decided it:

- Docker's restart policy reacts to a container exit and to a daemon restart, nothing else. The request to restart on `unhealthy` has been open since November 2016 and the patch that did it was rejected.
- Podman has `HealthOnFailure=kill`. Its manual says: "Once the container turns unhealthy, it gets killed, and systemd restarts the service."
- systemd has exponential restart delay (`RestartSteps=`, since version 254), start limits and a failure hook. Ubuntu 24.04 ships systemd 255 and Podman 4.9.3, and both have every setting used below.
- Nomad is under the Business Source License 1.1, which is not an open-source licence. The small Kubernetes distributions need a GPU device plugin and much more upkeep for one container.

## 2. Comparison

| Option | On crash | On failing health probe | Start at boot | GPU | Extra memory and moving parts | Licence | WSL2 | Verdict |
|---|---|---|---|---|---|---|---|---|
| Podman Quadlet under systemd | Restarts, with back-off | Podman kills the container, systemd restarts it | Yes, `[Install]` in the file | CDI device `nvidia.com/gpu=all` | No daemon; one small `conmon` process | Apache-2.0 | Yes, with systemd enabled; GPU path not tested here | **Primary** |
| Docker Engine + Compose (`restart`, `healthcheck`) | Restarts; delay doubles from 100 ms up to 1 min | Nothing. The container stays `unhealthy` | Yes, if the Docker service is enabled | `--gpus` or a Compose device reservation; uses CDI since 29.2 | `dockerd` and `containerd` daemons | Engine: Apache-2.0. Desktop: paid plan at 250+ staff or USD 10M+ revenue | Yes | Not enough alone |
| The same plus autoheal | As above | autoheal restarts it (polls every 5 s) | Yes | As above | One more container, with access to the Docker socket | MIT; last commit September 2025 | Yes | **Fallback** |
| Plain systemd unit (native binary, or wrapping `docker run`) | Restarts, with back-off | Only if the app sends `WATCHDOG=1` (`WatchdogSec=`), or a separate timer probes it | Yes | Native: direct. Docker: as Docker | None | LGPL (not re-checked) | Yes | Good for a native binary; for a container, Quadlet is less work |
| Docker Swarm, one node | Starts a new task | Replaces the unhealthy task (training material; not found in official docs) | Yes | No `--gpus` on `docker service create`; needs generic resources and NVIDIA as default runtime | Swarm state store and overlay network on top of Docker | Apache-2.0 | Not verified | Works; GPU set-up is awkward |
| Nomad, one node | Restarts (`restart` block) | Restarts (`check_restart` block) | Yes, agent as a systemd service | Separate `nomad-device-nvidia` plugin; tested with the Docker driver only | Nomad agent, plugin and Docker | BUSL 1.1, licensor IBM | Not verified | Rejected: licence risk and more parts |
| k3s, k0s, MicroK8s | Restarts the pod | Liveness probe restarts it | Yes | NVIDIA device plugin or GPU Operator | Stated minimums: k3s server 2 cores and 2 GB RAM; k0s 1 vCPU and 1 GB; MicroK8s 540 MB. Plus API server, datastore, CNI, certificates, upgrades | Apache-2.0 | Yes, heavier | Comparison only: most features, most upkeep |
| supervisord, s6, runit | Restart on exit | None built in | Need an init system to start them | Process level only | One more supervisor | Permissive (not re-checked) | Yes | Add nothing over systemd |
| Monit | Restarts | Yes: HTTP check, then a restart command | Yes, as its own service | Process level only | One daemon | AGPL | Yes | Works; duplicates systemd |

Docker details, all verified in Docker's docs:

- The restart delay starts at 100 ms, doubles each time, stops growing at 1 minute, and resets after the container has run for 10 seconds.
- `always` and `unless-stopped` never give up. Only `on-failure:N` has a limit.
- `docker inspect -f "{{ .RestartCount }}" NAME` gives the restart count.
- Engine 29 release notes up to 29.10.1 contain no change that restarts unhealthy containers.

What people add for the unhealthy case: autoheal; a cron job or timer that runs `docker ps -f health=unhealthy` and restarts the hits; Swarm mode; or a health command that kills PID 1 on failure. The last one is unreliable for a hung process, because a blocked main thread may never handle the signal (inference).

Fallback set-up in short: `restart: unless-stopped`, a `healthcheck` on `/readyz` with `start_period: 15m`, the label `autoheal=true` on the service, and the autoheal container with the Docker socket mounted.

Nomad licence detail: the grant allows production use unless you offer Nomad to third parties, hosted or embedded, in a product that competes with IBM's paid Nomad. A face-recognition product probably does not compete, but that is a legal reading, and the terms can change per version. Apache-licensed tools carry no such question.

## 3. Minimal working example (primary option)

Save as `/etc/containers/systemd/fastpipe.container`. The image must already be in local storage (`podman load` or `podman build`).

```ini
[Unit]
# Name shown by systemctl and in the journal.
Description=fastpipe face-recognition service
# Start after the network is up and after the NVIDIA toolkit has written its CDI spec for this boot.
After=network-online.target nvidia-cdi-refresh.service
# Pull the network-online target into the boot, so the ordering above has something to wait for.
Wants=network-online.target
# Count starts over a 6 hour window.
StartLimitIntervalSec=6h
# Allow 12 starts in that window. The next one is refused and the unit becomes "failed".
StartLimitBurst=12
# When the unit becomes "failed", start this unit (you write it; for example one curl to a webhook).
OnFailure=fastpipe-alert.service

[Container]
# Image to run.
Image=fastpipe-service
# Fixed container name, so podman commands and monitoring can refer to it.
ContainerName=fastpipe
# Never contact a registry. Needed for sites without internet.
Pull=never
# Give the container the GPU and the NVIDIA driver libraries through CDI.
AddDevice=nvidia.com/gpu=all
# Publish the HTTP/WebSocket port on the host.
PublishPort=8765:8765
# Probe run inside the container. Exit code 0 means healthy. A 503 or a timeout makes it fail.
HealthCmd=python3 -c "import urllib.request as u; u.urlopen('http://localhost:8765/readyz', timeout=5)"
# Run the probe every 30 seconds.
HealthInterval=30s
# A probe that takes longer than 10 seconds counts as failed.
HealthTimeout=10s
# Four failures in a row (about 2 minutes) mark the container unhealthy.
HealthRetries=4
# Failures in the first 15 minutes do not count. Covers the first TensorRT engine build.
HealthStartPeriod=15m
# When the container turns unhealthy, kill it. systemd then sees a failed service.
HealthOnFailure=kill

[Service]
# Restart whenever the container stops for any reason other than "systemctl stop".
Restart=always
# Wait 10 seconds before the first restart.
RestartSec=10
# Grow the wait in 4 steps: 10 s, 19 s, 35 s, 64 s, then 120 s for every later restart.
RestartSteps=4
# Longest wait between restarts.
RestartMaxDelaySec=2min
# Do not pass through the "failed" state between automatic restarts, so OnFailure= runs once, when systemd gives up.
RestartMode=direct
# Time allowed for Podman to create and start the container (not for the app to become ready).
TimeoutStartSec=300

[Install]
# Start at boot.
WantedBy=multi-user.target
```

Deploy and check:

```sh
sudo /usr/lib/systemd/system-generators/podman-system-generator --dryrun  # prints the generated unit or the parse error
sudo systemctl daemon-reload              # generates fastpipe.service from the file
sudo systemctl start fastpipe.service     # "systemctl enable" is not needed and does not work for generated units
systemctl show fastpipe.service -p ActiveState -p Result -p NRestarts   # state and restart count
journalctl -u fastpipe.service -f         # application logs plus every restart, with exit status
sudo podman ps --filter name=fastpipe     # shows (starting), (healthy) or (unhealthy)
```

Notes:

- Requirements: Podman 4.9 or later, systemd 254 or later, NVIDIA Container Toolkit 1.18 or later (it writes the CDI spec at boot). Run `nvidia-ctk cdi list` to see the device names.
- The probe uses Python because the image has it. `curl -fsS -m 5 http://localhost:8765/readyz` is the same check if the image has curl.
- Size `HealthStartPeriod` above the worst first-start time, or the container is killed mid-build. Keep the TensorRT engine cache on a volume so restarts do not rebuild it.
- `/readyz` must fail only for things a restart can fix. If it also reports, say, an unreachable camera, a camera outage will restart the service until the start limit stops it. In that case point `HealthCmd` at a narrower check.
- If `HealthStartPeriod` grows, grow `StartLimitIntervalSec` too. Twelve never-healthy cycles of about 17 minutes need 3.4 hours. If the window is shorter than that, the limit is never reached.
- To retry forever instead of stopping, set `StartLimitIntervalSec=0`. The 2 minute cap still applies.
- Without `RestartMode=direct` the alert unit also runs after every failed attempt, not only at the end. Remove the line if you want one alert per crash.
- Use `HealthOnFailure=kill` or `stop`, never `restart`, under systemd. Keep it a single container, not a pod: a pod is a second unit that needs its own restart settings. Both points come from the Podman maintainers.
- `Notify=healthy` (unit counts as started only when healthy) exists in newer Podman but is not in 4.9.3, and had a bug with long start periods until 6.2.0. It is left out.
- On SELinux hosts add `SecurityLabelDisable=true` under `[Container]`.
- Updates at offline sites: load the new image under the same name and restart the unit. `AutoUpdate=local` with `podman auto-update` does this for you.
- Test the hung case from the host: `sudo kill -STOP $(sudo podman inspect -f '{{.State.Pid}}' fastpipe)` freezes the container's main process. If that process is the server, the container should be killed and restarted after about 2 minutes (inference; not run).

WSL2:

- Set `systemd=true` under `[boot]` in `/etc/wsl.conf`. Ubuntu installed with `wsl --install` already has it.
- Microsoft states that systemd services do not keep a WSL instance alive. Set `instanceIdleTimeout=-1` under `[general]` in the `.wslconfig` file in the Windows user profile. The default shuts an idle distro down after 15 seconds.
- Windows does not start WSL at boot. A Task Scheduler task that runs `wsl.exe` at start-up or log-on is the usual way (not verified against Microsoft docs).
- Use NVIDIA Container Toolkit 1.20.0 or later. Version 1.19.1 left `libnvcuvid.so` and `libnvidia-encode.so` out of the CDI spec on WSL2, which broke video decode and encode. Re-test NVDEC after every toolkit upgrade.

## 4. What happens in four cases

**Process crash.** The container exits. systemd logs the exit status, waits (10 s the first time), and starts a new container. `NRestarts` goes up by one. systemd does not reset the delay after a good run, so from the fifth restart on, each restart waits 2 minutes. A reboot, a manual stop and start (inference), or `systemctl reset-failed fastpipe.service` sets it back to 10 s. On systemd 258 or later a service can reset it itself with `RESTART_RESET=1`.

**Hung process, failing probe.** The process is alive, so nothing restarts it at first. Podman runs the probe every 30 s. After four failures in a row it marks the container unhealthy and kills it. systemd sees a failed service and restarts it as in the crash case. Time from hang to kill is about 2 minutes. If the process is stuck inside the kernel driver and cannot be killed, the next start will fail too; the start limit then stops the unit and fires the alert (inference). Only a reboot clears that.

**GPU driver error.** Three paths. The app gets a CUDA error and exits: crash case. The app stays up and `/readyz` reports the GPU check failing: hung case. The driver itself is broken (GPU dropped off the bus, or driver and library versions differ after an update): every restart fails again, delays grow to 2 minutes, and after 12 starts in 6 hours the unit stops as `failed` and `OnFailure=` starts the alert unit. It stays down until someone reboots or fixes the driver. `StartLimitAction=reboot` would reboot the machine at that point; it is left out because it can loop and does not suit WSL2. One known cause is avoided: NVIDIA documents that containers set up through the runtime hook can lose the GPU after `systemctl daemon-reload`, and that CDI injection, which this file uses, does not have that problem.

**Machine reboot.** systemd reads the Quadlet file, generates `fastpipe.service`, and starts it once the network is up and the CDI spec is written. The restart counter and the start-limit window begin at zero. The first probe failures are ignored for 15 minutes. On WSL2 this happens only when Windows starts the distro and the idle timeout is off.

## 5. Monitoring

One site:

1. **Logs and restart record: journald.** Already running. Commands are in section 3. Cap disk use with `SystemMaxUse=` in `journald.conf`.
2. **Alert that does not depend on any monitoring tool: `OnFailure=`.** The alert unit runs when the service has given up.
3. **Beszel (MIT).** Install the agent on the GPU machine as a binary under systemd. It reads the GPU through `nvidia-smi` or NVML (set `GPU_COLLECTOR=nvml`) and reports usage, memory, temperature and power. It lists Docker and Podman containers with their health (for Podman it needs the Podman API socket, `podman.socket`), and systemd services (agent 0.17 or later). Add a network monitor of type HTTP on `/readyz` (agent 0.20 or later); a response of 400 or above counts as a loss. Alerts exist for system down, failed systemd services, container health, monitor loss and metric thresholds, and go out by e-mail or webhook-style services.
4. **Hub.** One small web application. For a single isolated site, run it on the same machine or on any PC on that network.

Overhead: the Beszel docs call the agent lightweight. I did not measure it. Whether Beszel can alert on GPU temperature specifically is not verified.

A handful of sites:

- Run one hub in a place every site can reach. Each agent dials out to the hub over WebSocket (`HUB_URL` and `TOKEN`), so no site needs an open inbound port.
- Set `HEARTBEAT_URL` on the hub so an outside service notices if the hub itself dies.
- A site without internet cannot report out. Give it a local hub and a local alert (on-site e-mail server, a webhook on the local network, or a light driven by the `OnFailure=` unit), and read its history on visits. No tool fixes missing connectivity.

Other tools checked:

- **Prometheus + node exporter + GPU exporter + Alertmanager + Grafana.** The standard stack, five parts to run. node exporter with `--collector.systemd --collector.systemd.enable-restarts-metrics` exposes unit state and `node_systemd_service_restart_total`. `nvidia_gpu_exporter` (MIT) reads `nvidia-smi` or NVML. DCGM exporter (Apache-2.0) is NVIDIA's own and aimed at data-centre GPUs; WSL2 support is not verified. Grafana is AGPLv3: fine to run unmodified, get legal advice before modifying or bundling it. Choose this stack when sites number in the tens, or when the service exports its own metrics.
- **Uptime Kuma 2.5 (MIT).** HTTP, keyword, JSON-query and push monitors, 90+ notification services. Useful if you want a check on the JSON body of `/readyz` or a status page. Needs Node.js or its own container.
- **Gatus 5.38 (Apache-2.0).** Same job from one binary and one YAML file, with conditions such as `[STATUS] == 200` and `[BODY].status == UP`. Easier to ship to sites as a file.
- **Netdata.** The agent is GPLv3+, but the dashboard is under the proprietary NCUL1 licence and the free cloud plan covers 5 nodes. Do not bundle it in a product.
- **Dozzle (MIT).** A live log viewer for Docker. Use it with the Docker fallback. With Quadlet the logs are in journald.

## 6. Sources

Docker
- https://docs.docker.com/engine/containers/start-containers-automatically/ : restart policies act on exit and daemon restart only.
- https://docs.docker.com/reference/cli/docker/container/run/ : restart delay 100 ms to 1 min, reset after 10 s, `RestartCount`, health flags.
- https://github.com/moby/moby/issues/28400 : restart on unhealthy, open since November 2016; PR 22719 not merged; comments from April 2026.
- https://docs.docker.com/engine/release-notes/29/ : 29.10.1 dated 2026-11-24; CDI for `--gpus` in 29.2.0.
- https://docs.docker.com/subscription/desktop-license/ : Docker Desktop terms; Docker Engine licence unchanged.
- https://github.com/willfarrell/docker-autoheal : label, socket mount, defaults, MIT, last commit.
- https://docs.docker.com/reference/cli/docker/service/create/ : Swarm restart flags; no `--gpus` flag.
- https://docs.docker.com/reference/cli/dockerd/ : `node-generic-resources` example for NVIDIA GPUs.
- https://github.com/jpetazzo/container.training/blob/main/slides/swarm/healthchecks.md : Swarm terminates unhealthy tasks (training material, not official docs).

Podman and systemd
- https://docs.podman.io/en/latest/markdown/podman-container.unit.5.html : current Quadlet keys (health, `Notify`, `AutoUpdate`, `Pull`).
- https://manpages.ubuntu.com/manpages/noble/man5/podman-systemd.unit.5.html : Podman 4.9.3 on Ubuntu 24.04, the quoted sentence, `[Install]` handling, dry-run command.
- https://github.com/podman-container-tools/podman/issues/28081 : maintainers on `kill` or `stop` with `Restart=always`, and the pod pitfall.
- https://github.com/podman-container-tools/podman/issues/27290 : `Notify=healthy` start-period bug, fixed in 6.2.0.
- https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html : `Restart=`, `RestartSec=`, `RestartSteps=`, `RestartMaxDelaySec=`, `RestartMode=`, `WatchdogSec=`.
- https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html : `StartLimitIntervalSec=`, `StartLimitBurst=`, `StartLimitAction=`, `OnFailure=`.
- https://man.archlinux.org/man/systemd.service.5.en : restart counter is not reset by a successful restart; `reset-failed`; the start-limit window caveat.
- https://raw.githubusercontent.com/systemd/systemd/main/man/sd_notify.xml : `WATCHDOG=1`; `RESTART_RESET=1` added in 258.
- https://github.com/systemd/systemd/releases/tag/v254 : `RestartSteps=`, `RestartMaxDelaySec=`, and `RestartMode=direct` holding back `OnFailure=` until the final state.
- https://runwisp.com/blog/systemd-timer-email-on-failure/ : test on systemd 259; default mode alerts on every attempt, `direct` alerts once at give-up (secondary source).
- https://manpages.ubuntu.com/manpages/noble/man5/systemd.service.5.html : Ubuntu 24.04 has systemd 255 with `RestartSteps=`.
- https://peng.fyi/post/count-systemd-service-restarts-nrestarts-and-dbus/ : `NRestarts` and the node exporter flags (secondary source).

WSL2 and NVIDIA
- https://learn.microsoft.com/en-us/windows/wsl/systemd : systemd in WSL2; services do not keep the instance alive.
- https://learn.microsoft.com/en-us/windows/wsl/wsl-config : `instanceIdleTimeout`, `vmIdleTimeout`, `[boot]` settings.
- https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/cdi-support.html : toolkit 1.20.2, `nvidia-cdi-refresh`, Podman `--device nvidia.com/gpu=all`.
- https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/troubleshooting.html : GPU loss after `daemon-reload`; CDI avoids it.
- https://github.com/NVIDIA/nvidia-container-toolkit/issues/1864 : WSL2 video libraries missing in 1.19.1, fixed in 1.20.0.

Other orchestrators
- https://raw.githubusercontent.com/hashicorp/nomad/main/LICENSE : BUSL 1.1, licensor IBM, additional use grant.
- https://developer.hashicorp.com/nomad/plugins/devices/nvidia : separate NVIDIA plugin, Docker driver.
- https://developer.hashicorp.com/nomad/docs/job-specification/check_restart : restart on failing checks.
- https://docs.k3s.io/installation/requirements , https://docs.k0sproject.io/stable/system-requirements/ , https://canonical.com/microk8s/compare : minimum CPU and memory.
- https://mmonit.com/monit/ : Monit restarts services; AGPL.

Monitoring
- https://beszel.dev/guide/what-is-beszel , https://beszel.dev/guide/gpu , https://beszel.dev/guide/network-monitors , https://beszel.dev/guide/environment-variables , https://github.com/henrygd/beszel/releases : metrics, GPU collectors, HTTP monitors, outbound agent connection, heartbeat, systemd and container-health alerts, MIT.
- https://github.com/louislam/uptime-kuma : 2.5.13, monitor types, MIT.
- https://github.com/TwiN/gatus : 5.38.0, conditions, Apache-2.0.
- https://www.netdata.cloud/blog/important-changes-to-the-netdata-agent-dashboard/ : GPLv3+ agent, NCUL1 dashboard, 5-node plan.
- https://grafana.com/licensing/ : Grafana is AGPLv3.
- https://github.com/utkuozdemir/nvidia_gpu_exporter , https://github.com/NVIDIA/dcgm-exporter , https://github.com/amir20/dozzle : licences and scope.

Not verified:

- The Quadlet file was written from the manuals and not executed. Run the dry-run command first.
- Podman with CDI and NVDEC inside WSL2 was not tested.
- That Swarm replaces unhealthy tasks is not stated in the official docs I read.
- Memory use of `dockerd`, the Nomad agent and the Beszel agent was not measured.
- The Task Scheduler method for starting WSL at Windows boot.
- Whether `WATCHDOG=1` sent from inside a Podman container reaches systemd.
- Licences of systemd, supervisord, s6 and runit were not re-checked.
- Kubernetes probe behaviour and the k3s GPU set-up are from general knowledge, not re-read for this file.
