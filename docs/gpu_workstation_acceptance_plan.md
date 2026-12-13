# GPU workstation delivery acceptance and benchmark plan

Project #24, action #175. This is a checklist for accepting a delivered CUDA workstation and establishing a
reproducible baseline for Dieter's local-model work. It does not recommend a purchase, contact a seller, or run an
unsafe stress test. The executable benchmark belongs in the private research repository; this public document
defines what it must record and how to run it.

## Outcome and stop rules

Accept the machine only when its parts match the paid invoice, storage and memory pass basic health checks, the GPU
can repeatedly run the same inference and training workload without errors or unexplained throttling, and all raw
results have been saved. Use the seller's return window as the deadline.

Stop a test immediately for smoke or burning smell, electrical noise accompanied by instability, a fan that is not
turning when it should, repeated driver resets, display corruption, a temperature at or above the component's
published operating limit, or a power/thermal shutdown. Do not change voltage, flash firmware, overclock, bypass a
power limit, open a PSU, or leave a new machine running unattended. A failed check is evidence for return/support,
not a reason to make the test harsher.

## Before delivery

- Save the dated invoice/listing, seller contact, return deadline, warranty, and exact promised GPU, CPU, motherboard,
  RAM layout, storage, PSU model/wattage, and cooling. Record serial numbers only in private project records.
- Prepare a grounded outlet or quality surge protector, Ethernet, monitor, keyboard, and enough airflow around the
  case. Do not put a high-draw workstation on an unknown extension lead.
- Download from official sources only: the current OS installer, motherboard/network drivers if needed, and the
  current NVIDIA production driver. Keep hashes or release versions in the private acceptance record.
- Make a blank results folder outside this public repository, named with the machine ID and acceptance date. Save
  every command, log, screenshot, and the final pass/fail sheet there.

## Delivery acceptance checklist

### 1. Inspect before powering on

- Photograph the sealed box and every side of the system. Note dents, liquid marks, loose glass, bent brackets,
  disconnected cables, loose screws, or a GPU that has shifted in its slot.
- With power disconnected, verify that the GPU is seated and supported, its PCIe power plugs are fully inserted,
  RAM is latched, cooler and fans are secure, and no packing material remains inside. Do not open warranty seals.
- Match visible model labels to the invoice. Record the chassis, GPU, PSU, storage, and motherboard labels privately.
  If a promised part cannot be verified without disassembly, mark it unverified rather than guessing.

### 2. First boot and component identity

- Enter firmware setup before booting the OS. Record firmware version, CPU, total RAM, detected drives, and idle CPU
  temperature. Load no performance or overclock profile during acceptance. Confirm the clock is correct and Secure
  Boot state is understood.
- In the OS, capture the hardware inventory and free disk space. On Linux save `lspci -nn`, `lsblk -o
  NAME,MODEL,SERIAL,SIZE,TYPE,FSTYPE`, `lscpu`, and `sudo dmidecode -t baseboard -t memory` to the private results
  folder. Redact serials before sharing.
- Save `nvidia-smi -q` and `nvidia-smi --query-gpu=timestamp,name,uuid,pci.bus_id,driver_version,memory.total,
  vbios_version,power.limit,temperature.gpu --format=csv`. GPU name and dedicated VRAM must match the invoice; a
  24 GB-class card should report approximately 24 GiB, allowing for unit/reporting differences.
- Check Device Manager or `dmesg`/`journalctl -k` for unknown devices, corrected hardware errors, PCIe errors, GPU
  faults, or storage errors. Reboot twice and confirm the inventory remains stable.

### 3. CPU RAM and storage health

- Run the bootable MemTest86 default test for at least four complete passes. Acceptance result: zero errors. Save the
  result screen/report. This checks system RAM, not GPU VRAM.
- Read SMART/NVMe health with the vendor utility or `smartctl -x <device>` / `nvme smart-log <device>`. Reject or
  investigate any critical warning, failing self-assessment, media/data-integrity error, or unexplained prior error
  log. Record power-on hours and percentage used; interpret them in light of whether the machine was sold as new or
  used.
- Run each drive's built-in short self-test, then its long/extended self-test while there is no valuable data on the
  machine. Save the before/after health reports. Do not use destructive write tests on a delivered OS drive.
- Run a normal CPU workload for 15 minutes while logging clocks and temperatures. The acceptance condition is no
  crash, calculation error, unexpected thermal shutdown, or sustained clock collapse; compare temperatures with the
  CPU vendor's published limit rather than a generic internet threshold.

### 4. GPU VRAM stability and sustained load

Use two bounded tests, with stock settings and live monitoring:

1. A GPU-memory test that covers at least 90% of otherwise-free VRAM for two complete passes. Prefer NVIDIA DCGM's
   memory diagnostic where the card/driver supports it; otherwise use a maintained CUDA memory tester whose source
   and exact commit are recorded. Acceptance result: zero reported memory errors, CUDA errors, driver resets, or
   display corruption. Consumer GeForce cards often do not expose ECC counters, so an `N/A` ECC field is not itself
   a failure; record it as unsupported.
2. The PyTorch inference and training benchmark below, first as a five-minute smoke run, then for 30 minutes. Log
   once per second with `nvidia-smi dmon -s pucvmet -d 1 -o DT` (or an equivalent supported query). Acceptance result:
   all iterations complete, outputs remain finite, repeated results are within the tolerance below, and the log has
   no thermal/power shutdown, driver reset, or unexplained sustained throttling.

After each test, inspect the OS kernel/system log and `nvidia-smi -q` again. Preserve the failure output before
rebooting. A test that crashes is not rerun indefinitely: reproduce it once from a cold reboot, then use the two logs
for seller/manufacturer support.

## Operating-system and CUDA/PyTorch setup

Use Ubuntu LTS as the primary host unless a required application proves Windows-only. It is the simpler target for
remote development, containers, SSH, and an unattended local inference service. Keep Windows as an alternative via a
separate drive or later reinstall, not an unplanned dual-boot change during the return window.

1. Update motherboard firmware only if the vendor release notes fix a relevant stability or security problem; save
   the original version first. Install OS security updates and the current NVIDIA production driver from the OS or
   NVIDIA's official repository. Do not install a standalone CUDA Toolkit merely to make PyTorch work: official
   PyTorch wheels include their CUDA runtime. Install a toolkit later only if compiling CUDA code requires it.
2. Confirm `nvidia-smi` sees the expected GPU before installing Python packages. The CUDA version displayed by
   `nvidia-smi` is the newest runtime the driver supports, not necessarily an installed toolkit. NVIDIA documents
   backward/minor-version compatibility and the minimum driver required for each CUDA family.
3. Create a dedicated virtual environment with a currently supported Python version. On the setup date, use the
   command generated by PyTorch's official **Start Locally** selector for Linux, Pip, Stable, and a CUDA runtime
   supported by the installed driver. Do not copy a versioned install command from this plan because those versions
   age.
4. Save the selector choices and exact command, then capture `python --version`, `python -m pip freeze`,
   `python -m torch.utils.collect_env`, `nvidia-smi -q`, the OS release, and the Git commit of the private benchmark.
   Turn the resolved Python dependencies into a lock file in the private research repository.
5. Verify `torch.cuda.is_available()` is true, the reported device name is correct, and
   `torch.cuda.get_device_properties(0).total_memory` is consistent with `nvidia-smi`. Reboot and run the verification
   again before benchmarking.
6. After acceptance, enable disk encryption, automatic security updates, a non-admin daily account, SSH keys only,
   host firewall, and encrypted backups of code/configuration. Bind any inference API to localhost or the private
   network; do not expose it directly to the internet. Keep model weights and private datasets out of general cloud
   backup unless their licence and privacy classification allow it.

Authoritative references: [PyTorch Start Locally](https://pytorch.org/get-started/locally/), [NVIDIA CUDA
compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/), [NVIDIA `nvidia-smi`
reference](https://docs.nvidia.com/deploy/nvidia-smi/), and [NVIDIA DCGM diagnostics](https://docs.nvidia.com/datacenter/dcgm/latest/user-guide/dcgm-diag.html).

## Reproducible benchmark specification

The private research repository should add one CLI, for example `python -m benchmarks.acceptance`, and a locked
environment. It must run without downloading a model so the same first result is possible even if a model registry
changes. Use a fixed synthetic token stream and a small decoder-only Transformer implemented with pinned PyTorch
APIs. This is an acceptance baseline, not a claim about real model quality.

### Fixed workload

Record the following as versioned configuration, not hidden defaults:

| Workload | Fixed input | Primary measurements |
|---|---|---|
| Inference latency | batch 1, sequence 2,048, fixed 8-layer decoder, FP16, 20 warmups + 100 timed passes | median and p95 milliseconds/pass; peak allocated/reserved VRAM |
| Inference throughput | batch 8, sequence 2,048, same model and dtype, 20 warmups + 100 timed passes | tokens/second; peak VRAM |
| Training | batch 4, sequence 1,024, same model, FP16 autocast, AdamW, 20 warmups + 200 timed steps | samples/second, tokens/second, median step time, peak VRAM, first/final loss |
| Full-VRAM training | automatically increase gradient-accumulation/model width until 80-90% of VRAM is reserved, never allocate the last 10% | same metrics plus chosen shape and headroom |

The implementation must:

- set and report a seed; generate inputs locally; use the same saved initial weights for comparisons;
- call `model.eval()` and `torch.inference_mode()` for inference, and `model.train()` for training;
- synchronize CUDA immediately before and after each timed region because GPU calls are asynchronous;
- reset and report PyTorch peak-memory statistics for each workload;
- reject non-finite outputs, gradients, or loss and exit nonzero on any CUDA out-of-memory or runtime error;
- emit one machine-readable JSON result plus a human-readable summary, with units on every metric;
- include config, Git commit, UTC timestamp, OS, CPU/RAM, GPU name/UUID/VRAM, driver, PyTorch/Python/CUDA runtime,
  clocks/power settings if changed, and SHA-256 of the initial weights and synthetic input;
- keep raw per-iteration timings so median, p95, variability, and warmup removal can be audited.

Do not enable `torch.backends.cudnn.benchmark` for the reproducibility run. Record deterministic-algorithm settings;
if a selected CUDA operation has no deterministic implementation, fail clearly or document the exact exception
instead of silently changing modes. Determinism is useful for correctness comparisons, but performance results still
need repeated runs because clocks, temperature, and OS activity vary.

### Run protocol and comparison rule

1. Close optional applications, record ambient temperature if available, select the normal stock power profile, and
   reboot. Do not manually lock clocks for the delivery test.
2. Start the one-second GPU telemetry log. Run the smoke profile, inspect for errors, then run the 30-minute profile.
3. From a cold reboot, repeat the complete benchmark three times. Keep every result, including failures. Never keep
   only the fastest run.
4. For each metric report all three values, median, and coefficient of variation. Investigate if throughput or
   latency varies by more than 5% between otherwise identical runs, or if final loss differs beyond a small explicit
   tolerance established by the benchmark's deterministic reference test. Variation is an investigation trigger,
   not automatic proof of bad hardware.
5. Add a CPU run of the smallest inference workload as a wiring check, not a performance target. Add a second GPU
   result after any driver/PyTorch change; never overwrite the original acceptance baseline.
6. Once the machine passes the synthetic baseline, add two separately versioned real-workload profiles: 7-8B 4-bit
   local inference (prompt processing and generated tokens/second, time to first token, peak VRAM) and a short 7-8B
   QLoRA training sample (tokens/second, step time, peak VRAM, loss). Pin model revision, tokenizer revision, dataset
   fixture, quantization settings, context length, and generation parameters. Check licence before downloading.

## Acceptance record

Complete one private summary with `pass`, `fail`, or `not supported` for every row:

| Area | Required evidence | Pass condition |
|---|---|---|
| Purchase | invoice/listing, return and warranty dates | terms and promised parts are recorded |
| Physical | arrival photos and inspection notes | no shipping damage or loose critical component |
| Identity | firmware/OS inventory and `nvidia-smi` | parts and at least 24 GB dedicated VRAM match |
| System RAM | MemTest86 report | four passes, zero errors |
| Storage | SMART/NVMe reports and self-tests | no critical warning, failed test, or media error |
| GPU VRAM | memory-test log | target coverage completed with zero reported errors |
| Sustained GPU | benchmark JSON, telemetry, system log | no crash/reset/non-finite result; stable repeated metrics |
| Thermals/power | telemetry plus component specifications | below published limits; no shutdown or unexplained throttle |
| Reproducibility | three JSON runs, lock file, commit | environment and inputs identified; results within tolerance |
| Security/backup | post-acceptance checklist | encryption, updates, access, firewall, and backup configured |

The decision is **accept**, **return**, or **ask seller/manufacturer with evidence**. Any exception should name the
failed row, attach its log, and state who owns the next step. Do not let troubleshooting consume the return window.

## Next project action

When a specific seller quote and exact component list are available, fill in the private acceptance record with the
promised parts, return deadline, and manufacturer limits. Then use the separate seller-validation action to request
the missing pre-purchase evidence. After delivery, implement the benchmark CLI in the private research repository,
pin its environment, and save the first three-run baseline there rather than in Dieter's public repository.
