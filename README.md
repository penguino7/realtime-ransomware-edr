# Real-Time Ransomware Detection and Prevention Based on File System I/O Behavior

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D6?logo=windows&logoColor=white)](#)
[![Kernel](https://img.shields.io/badge/Ring%200-Minifilter%20Driver%20C17%20%2F%20WDK-B71C1C)](#)
[![Agent](https://img.shields.io/badge/Ring%203-UserAgent%20Pure%20C%20Win32-1565C0)](#)
[![ML](https://img.shields.io/badge/ML-Python%203.11%20%7C%20Random%20Forest-2E7D32?logo=python&logoColor=white)](#)

**English** | [Vietnamese](README.vi.md)

> A real-time **crypto-ransomware detection and prevention EDR system** for Windows 64-bit powered by **File System I/O telemetry** and **Shannon Entropy ΔH** tracking per **process group**, combining two-layer active defense: **instant Kernel-Mode I/O blocking** and **User-Mode process tree termination**.

---

## 1. Project Overview

### Objective

Static signature-based detection struggles against repacked ransomware variants and previously unseen malware families. This project builds an end-to-end **real-time crypto-ransomware detection and prevention system** grounded in file system I/O behavior and entropy shifts per process group, targeting three core goals: early detection within the first few dozen affected files, near-zero false positives across I/O-intensive benign applications, and automated isolation and termination of malicious process trees to preserve user data.

![Three-stage system overview](Reports/Figures/en/system_overview.jpg)

### Technology Stack

| Layer | Technologies & Tools |
| :--- | :--- |
| **Kernel Mode — Ring 0** | C17, Windows Driver Kit, Filter Manager Minifilter, `fltmgr.lib`, Altitude `320600` |
| **User-Mode Agent — Ring 3 Native** | Pure C17, Win32 API `fltLib` & `advapi32`, Overlapped Named Pipes `RAGT` & `RCTL`, `SRWLOCK` |
| **ML Pipeline & Realtime Engine** | Python 3.11, `scikit-learn`, `pandas`, `numpy`, `joblib`, `ctypes` Win32 API |

---

## 2. Live Demo

Real-time two-layer prevention test under `--mode terminate` against the multi-threaded **Conti** ransomware on an isolated Windows x64 VM populated with `1,000` multi-format decoy files:

- The Minifilter accurately groups the main payload and all spawned child processes including `cmd.exe`, `Conhost.exe`, `net.exe`, and `net1.exe` under **`GID = 85`**.
- Confirmation triggers immediately at **`Tick 2`** with `score = 1.0000` after an initial alert at `Tick 1` of `0.9961`, blocking kernel I/O and terminating the process with **`0.82 ms`** execution latency, `Errors = 0`, and `QueueFull = 0`.
- Post-mitigation **SHA-256** verification confirms **`966 / 1,000` files intact**, achieving a **`96.60%`** data protection rate.

![Real-time two-layer mitigation demo against Conti ransomware](Reports/Figures/demo_conti_blocking.png)

---

## 3. Key Results

| Evaluation Scenario | Focus | Results |
| :--- | :--- | :--- |
| **Scenario 1: Independent Test Set**<br>`21` sessions · `4,284` ticks across `5` **unseen** ransomware families & `16` benign sessions | Tick-level classification | **Accuracy `99.72%`** · **Precision `100.00%`** · **`0` FP** · **Recall `99.04%`** · **`12` FN** · **F1 `99.52%`** · **ROC-AUC `0.99993`** |
| **Scenario 1: Session-Level Early Detection**<br>After `2/3` confirmation rule | Coverage & earliness | **Session Recall `100%` — `5/5` unseen families** · **`0/16` benign false confirmations** · **`EDR@3 = 100%`** · **`EDS = 0.8800`** |
| **Scenario 2: Real-Time Prevention**<br>Windows x64 VM · `1,000` decoy files | **Conti** | Confirmed at **`Tick 2`** · Block latency **`0.82 ms`** · Protected **`966 / 1,000` files — `96.60%`** via SHA-256 |
| **Scenario 2: Real-Time Prevention**<br>Windows x64 VM · `1,000` decoy files | **LockBit** | Confirmed at **`Tick 3`** · Total reaction **`1.79 s`** · Protected **`753 / 1,000` files — `75.30%`** via SHA-256 |

---

## 4. System Architecture

```mermaid
%%{init: {'flowchart': {'curve': 'stepAfter'}}}%%
flowchart LR
    subgraph Kernel["Ring 0 — MinifilterDriver · RansomAgent.sys"]
        FM["Filter Callbacks: CREATE, READ, WRITE, SET_INFO"]
        PM["ProcessManager: PID -> GID & gBlacklistHead"]
        ENT["Entropy: 64KB IEEE-754 FastLog2"]
        KQ["Kernel FIFO 2,048 & CommWorkerThread"]
        FM --> PM --> ENT --> KQ
    end

    subgraph Agent["Ring 3 Native — UserAgent · RansomAgent.exe"]
        DL["DriverListener: FilterGetMessage & FilterSendMessage"]
        EQ["EventQueue: Ring Buffer 32,768"]
        CSV["IrpLogger: --collect -> CSV"]
        PS["PipeServer: RansomAgentEvents · RAGT"]
        CS["ControlServer: RansomAgentControl · RCTL 16B"]
        DL --> EQ
        EQ --> CSV
        EQ --> PS
        CS -->|"CMD_BLOCK_GID / UNBLOCK"| DL
    end

    subgraph Realtime["Ring 3 ML — Python Realtime · Src/Realtime/"]
        PC["PipeClient"]
        PT["ProcessTracker"]
        WM["WindowManager · 3 Windows"]
        FE["FeatureExtractor · 50 Features"]
        PR["Predictor · Random Forest θ=0.65 & 2/3 Rule"]
        RS["ProcessResponder · Self-Defense & 2-Layer Block"]
        CC["ControlClient · RCTL 16B"]
        PS -->|"Named Pipe RAGT"| PC --> PT --> WM --> FE --> PR --> RS --> CC
    end

    KQ -->|"Port \RansomAgentPort"| DL
    CC -.->|"Control Pipe RCTL"| CS
    DL -.->|"CMD_BLOCK_GID"| PM
```

---

## 5. How It Works

```mermaid
sequenceDiagram
    participant K as RansomAgent.sys
    participant A as RansomAgent.exe
    participant E as RealtimeEngine
    participant R as ProcessResponder

    K-->>A: IRP_RECORD 1,069B — I/O & PID/GID Lifecycle
    A-->>E: Named Pipe RAGT — batches up to 64 records
    E->>E: Group by GID -> Every 10 new paths -> Emit Tick
    E->>E: Extract 50 features -> Score via Random Forest θ = 0.65
    alt 2/3 confirmation rule satisfied with first notify = True
        E->>R: Trigger mitigation & run self-protection check
        R->>A: RCTL 16B Frame — CMD_BLOCK_GID
        A->>K: FilterSendMessage — CMD_BLOCK_GID
        K->>K: Insert GID into gBlacklistHead -> STATUS_ACCESS_DENIED
        opt Mode terminate or user selects [T] in interactive
            R->>R: Verify QueryFullProcessImageNameW -> TerminateProcess
        end
    end
```

### Detection and Two-Layer Response Flow

```mermaid
%%{init: {'flowchart': {'curve': 'stepAfter'}}}%%
flowchart LR
    IO["I/O Stream by GID"] --> TICK["10 New Target Paths · 3 Windows"]
    TICK --> ML["50 Features · Random Forest"]
    ML --> RULE{"P ≥ 0.65 & 2/3 Ticks?"}

    RULE -- "No" --> CONT["Continue Monitoring"]
    RULE -- "Yes" --> GUARD{"Protected Process?"}

    GUARD -- "Yes" --> SKIP["Skip Mitigation"]
    GUARD -- "No" --> MODE{"--mode"}

    MODE -- "alert" --> M1["Alert Only"]
    MODE -- "block" --> M2["Layer 1 · Kernel I/O Block"]
    MODE -- "interactive" --> M3["Layer 1 · Kernel Block · Prompt T/U/K"]
    MODE -- "terminate" --> M4["Layer 1 · Kernel Block · Layer 2 · Kill PIDs"]
```

---

## 6. Machine Learning Pipeline

### Training Set

| Class | Sessions | Ticks | Share | Composition |
| :--- | ---: | ---: | ---: | :--- |
| **Benign** | 26 | 3,452 | 57.0% | Office, imaging, dev & compile, 7-Zip AES-256, `pip`/`venv`, backup, installers for `Git`, `Node.js`, `Python`, `VLC`, `Notepad++`, uninstallers |
| **Ransomware** | 12 | 2,605 | 43.0% | `7` families: **Akira**, **Cerber**, **Conti**, **Jigsaw**, **LockBit**, **Locky**, **Ryuk** |
| **Total** | **38** | **6,057** | **100.0%** | File: `Data/Processed/dataset.csv` · GIDs in [`target_gids.json`](Data/Metadata/target_gids.json) |

### Independent Test Set

| Class | Sessions | Ticks | Share | Composition |
| :--- | ---: | ---: | ---: | :--- |
| **Benign** | 16 | 3,034 | 70.8% | Web browser, 7-Zip, WinRAR extraction, **LibreOffice** & **VS Code** installers, uninstaller, backup, compile, long mixed workloads |
| **Unseen Ransomware** | 5 | 1,250 | 29.2% | `5` completely unseen families: **Babuk**, **Maze**, **Phobos**, **Thanos**, **WannaCry** |
| **Total** | **21** | **4,284** | **100.0%** | File: `Data/Processed/test_dataset.csv` |

![Tick distribution across training and test sets](Reports/Figures/en/dataset_tick_distribution.png)

### Feature Distribution & Model Selection

The **50 behavioral features** span 3 sliding windows with `23` Short, `8` Medium, and `19` Long metrics; the optimal **Random Forest** selected via 5-fold × 5-seed family-grouped OOF uses `n_estimators = 300`, `max_depth = None`, `min_samples_split = 2`, `min_samples_leaf = 2`, `max_features = 'log2'`, `class_weight = 'balanced'` at decision threshold **`θ = 0.65`**:

![Key feature distributions between Benign and Ransomware](Reports/Figures/en/feature_distributions.png)

![Threshold sweep and optimal threshold selection](Reports/Figures/en/threshold_selection.png)

![Top 15 most important features of the Random Forest model](Reports/Figures/en/feature_importance.png)

---

## 7. Experimental Results

### 7.1. Offline Evaluation

| Metric | 5×5 OOF Mean · `6,057` ticks | Independent Test · `4,284` ticks |
| :--- | ---: | ---: |
| **Accuracy** | 99.31% | **99.72%** |
| **Precision** | 100.00% | **100.00%** |
| **Tick Recall** | 98.39% | **99.04%** |
| **F1-Score** | 99.19% | **99.52%** |
| **Tick FPR** | 0.00% | **0.00%** |
| **TP / FP / FN / TN** | 2,563.0 / 0.0 / 42.0 / 3,452.0 | **1,238 / 0 / 12 / 3,034** |
| **ROC-AUC / PR-AUC** | 0.9982 · Mean CV 0.9993 / 0.9981 | **0.99993 / 0.99984** |
| **Session Recall** | 100.0% — `12/12` sessions · `7` families | **100.0% — `5/5` unseen families** |
| **Benign False Confirmations** | 0.0 · `max = 0` | **0 / 16 · `0` alerts, `0` confirms** |
| **Macro / Worst Session Tick Recall** | 98.12% / 90.40% | **99.04% / 96.40%** |
| **EDR@3 / EDR@5 / EDR@10** | — / 83.33% / — | **100.0% / 100.0% / 100.0%** |
| **EDS at α = 0.8** | 0.7220 | **0.8800** |

![Per-session mean probability and confirmation results on the 21 test sessions](Reports/Figures/en/test_session_scores.png)

### 7.2. Real-Time Evaluation

| Ransomware Sample | Group `GID` | Confirmation Tick | Detection Time | Block Latency | Total Reaction | Affected Files | SHA-256 Protection Rate |
| :--- | :---: | :---: | ---: | ---: | ---: | ---: | ---: |
| **Conti** | `GID = 85` | **Tick 2** | 7.42 s | **0.82 ms** | 7.42 s | 34 / 1,000 | **96.60%** |
| **LockBit** | `GID = 3` | **Tick 3** | 1.40 s | 384.09 ms | **1.79 s** | 247 / 1,000 | **75.30%** |

---

## 8. Project Structure

```text
realtime-ransomware-edr/
├── MinifilterDriver/
│   ├── RansomAgent.inf
│   ├── RansomShared.h
│   ├── Protocol.md
│   ├── driver_entry.h / .c
│   ├── filter_callbacks.h / .c
│   ├── process_manager.h / .c
│   ├── entropy.h / .c
│   └── bin/
├── UserAgent/
│   ├── include/
│   ├── src/
│   └── bin/
├── Src/
│   ├── Core/
│   ├── Data/
│   ├── Features/
│   ├── Models/
│   ├── Training/
│   └── Realtime/
├── DataCollections/
│   ├── FileGenerator/
│   └── WorkloadSimulator/
├── Scripts/
├── Notebooks/
├── Data/
│   └── Metadata/target_gids.json
├── Models/
├── Reports/
│   └── Figures/
├── requirements.txt
├── README.md
└── README.vi.md
```

| Module | Primary Responsibility |
| :--- | :--- |
| `MinifilterDriver/` | Ring 0 Minifilter driver in C17 & WDK: intercepts file I/O, computes 64KB Shannon Entropy in kernel RAM, tracks `GID` process trees, and enforces kernel I/O blocking |
| `UserAgent/` | Pure C native `RansomAgent.exe` bridge: receives kernel records via Filter Port, writes CSV under `--collect`, and serves dual `RAGT` event & `RCTL` control Named Pipes under `--monitor` |
| `Src/Core`, `Src/Data`, `Src/Features` | Configuration, log cleaning via `target_gids.json`, 3-tier sliding window management, and 50-feature behavioral extraction |
| `Src/Models`, `Src/Training` | Random Forest wrapper, `2/3` confirmation rule, hybrid family/session 5-fold × 5-seed OOF splitting, threshold optimization, and early-detection metrics |
| `Src/Realtime/` | Real-time inference engine, `RAGT` event & `RCTL` control pipe clients, lifecycle tracker, and two-layer responder with self-protection guard |
| `DataCollections/` | Multi-format decoy generator `FileGenerator` and benign activity simulator `WorkloadSimulator` for sandbox data collection |
| `Scripts/` | Build scripts `build_driver.ps1`, `build_agent.ps1`, CLI runner `Run.py`, and SHA-256 damage verifier `MeasureDamage.py` |
| `Notebooks/` | 4 reproducible notebooks covering cleaning, feature extraction, model training, and independent test evaluation |
| `Models/` & `Reports/` | Serialized Random Forest model, CSV evaluation reports, and visual figures |

---

## 9. Getting Started

### Prerequisites

- **Operating System:** Windows 10/11 64-bit with `bcdedit /set testsigning on` enabled inside an isolated VM for loading the test-signed driver.
- **Python:** Python 3.11 x64.
- **Build Toolchain:** Visual Studio MSVC and Windows 11 WDK.

### 1. Set Up Python Environment

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Build Driver & UserAgent

```powershell
# Build Minifilter Driver -> MinifilterDriver\bin\RansomAgent.sys
.\Scripts\build_driver.ps1

# Build UserAgent -> UserAgent\bin\RansomAgent.exe
.\Scripts\build_agent.ps1
```

### 3. Load Driver & Run Real-Time Monitoring / Prevention

Open **2 Administrator PowerShell windows** under the same user account:

```powershell
# Window 1 — Load Minifilter and start UserAgent in monitor mode with RCTL control pipe
fltmc load RansomAgent
.\UserAgent\bin\RansomAgent.exe --monitor
```

```powershell
# Window 2 — Start real-time ML inference and active mitigation
# Choose one of 4 modes: alert | block | interactive | terminate
.\.venv\Scripts\python.exe -m Src.Realtime --mode terminate --show-ticks

# Unblock a GID previously isolated under block mode
.\.venv\Scripts\python.exe -m Src.Realtime --unblock <GID>
```

### 4. Generate Decoy Files, Collect Logs & Verify SHA-256 Integrity

```powershell
# Populate 1,000 multi-format decoy files
.\.venv\Scripts\python.exe -m DataCollections.FileGenerator.Main --count 1000 --profile general --size balanced --layout deep --session test_block

# Capture SHA-256 baseline prior to testing
.\.venv\Scripts\python.exe Scripts\MeasureDamage.py snapshot

# Collect CSV behavioral logs for training
.\UserAgent\bin\RansomAgent.exe --collect session_name.csv

# Verify intact file ratio after mitigation
.\.venv\Scripts\python.exe Scripts\MeasureDamage.py verify
```

### 5. Offline Model Training & Evaluation

Run the 4 notebooks in `Notebooks/` sequentially:

1. `CleanRawData.ipynb` — Filter noise and isolate target GIDs from `Data/Metadata/target_gids.json`.
2. `FeatureExtractor.ipynb` — Generate ticks and extract 50 behavioral features into `Data/Processed/`.
3. `TrainModels.ipynb` — Run 5-fold × 5-seed OOF search, select the optimal model & threshold, and save `Models/random_forest.joblib`.
4. `EvaluateModels.ipynb` — Evaluate on the 21 independent test sessions and export reports and figures into `Reports/`.
