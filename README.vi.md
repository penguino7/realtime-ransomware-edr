# Hệ Thống Phát Hiện và Ngăn Chặn Ransomware Theo Thời Gian Thực Dựa Trên Hành Vi I/O Hệ Thống Tệp

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D6?logo=windows&logoColor=white)](#)
[![Kernel](https://img.shields.io/badge/Ring%200-Minifilter%20Driver%20C17%20%2F%20WDK-B71C1C)](#)
[![Agent](https://img.shields.io/badge/Ring%203-UserAgent%20Pure%20C%20Win32-1565C0)](#)
[![ML](https://img.shields.io/badge/ML-Python%203.11%20%7C%20Random%20Forest-2E7D32?logo=python&logoColor=white)](#)

[English](README.md) | **Tiếng Việt**

> Hệ thống EDR phát hiện sớm và ngăn chặn **crypto-ransomware theo thời gian thực** trên Windows 64-bit dựa trên hành vi **File System I/O** và biến thiên **Shannon Entropy ΔH** theo từng **nhóm tiến trình**, kết hợp phòng thủ hai lớp: **khóa I/O trực tiếp tại Kernel Mode** và **chấm dứt cây tiến trình tại User Mode**.

---

## 1. Tổng quan dự án

### Mục tiêu

Các giải pháp phát hiện dựa trên chữ ký tĩnh thường khó ứng phó với biến thể ransomware đóng gói lại hoặc các họ mã độc chưa từng xuất hiện. Dự án xây dựng một hệ thống phát hiện và ngăn chặn **crypto-ransomware theo thời gian thực** dựa trên hành vi truy xuất hệ thống tệp và biến thiên entropy theo từng nhóm tiến trình, hướng tới ba mục tiêu cốt lõi: phát hiện sớm ngay trong những tệp đầu tiên bị tác động, duy trì tỷ lệ báo động giả cực thấp trên các ứng dụng lành tính có cường độ I/O cao, và tự động cô lập, chấm dứt tiến trình độc hại kịp thời nhằm bảo toàn tối đa dữ liệu người dùng.

![Luồng tổng quan 3 giai đoạn của hệ thống](Reports/Figures/system_overview.jpg)

### Công nghệ sử dụng

| Tầng hệ thống | Công nghệ & Công cụ |
| :--- | :--- |
| **Kernel Mode — Ring 0** | C17, Windows Driver Kit, Filter Manager Minifilter, `fltmgr.lib`, Altitude `320600` |
| **User-Mode Agent — Ring 3 Native** | Pure C17, Win32 API `fltLib` & `advapi32`, Overlapped Named Pipes `RAGT` & `RCTL`, `SRWLOCK` |
| **ML Pipeline & Realtime Engine** | Python 3.11, `scikit-learn`, `pandas`, `numpy`, `joblib`, `ctypes` Win32 API |

---

## 2. Minh họa thực tế

Ảnh chụp thực nghiệm ngăn chặn hai lớp ở chế độ `--mode terminate` đối với mẫu ransomware đa luồng **Conti** trên máy ảo Windows x64 cô lập với kho `1.000` tệp mồi đa định dạng:

- Hệ thống gom chính xác tiến trình chính cùng toàn bộ tiến trình con gồm `cmd.exe`, `Conhost.exe`, `net.exe` và `net1.exe` vào chung **`GID = 85`**.
- Xác nhận ngay tại **`Tick 2`** với `score = 1,0000` sau cảnh báo đầu tiên tại `Tick 1` đạt `0,9961`, khóa I/O tại Minifilter và chấm dứt tiến trình với độ trễ thực thi **`0,82 ms`**, `Errors = 0`, `QueueFull = 0`.
- Đối chiếu mã băm **SHA-256** xác nhận **`966 / 1.000` tệp nguyên vẹn**, đạt tỷ lệ bảo vệ **`96,60%`**.

![Demo ngăn chặn hai lớp đối với ransomware Conti trên máy ảo](Reports/Figures/demo_conti_blocking.png)

---

## 3. Kết quả nổi bật

| Kịch bản đánh giá | Chỉ số chính | Kết quả đạt được |
| :--- | :--- | :--- |
| **Kịch bản 1: Tập Test độc lập**<br>`21` phiên · `4.284` ticks gồm `5` họ ransomware **chưa từng thấy** và `16` phiên lành tính | Phân loại mức tick | **Accuracy `99,72%`** · **Precision `100,00%`** · **`0` FP** · **Recall `99,04%`** · **`12` FN** · **F1 `99,52%`** · **ROC-AUC `0,99993`** |
| **Kịch bản 1: Phát hiện sớm mức phiên**<br>Sau quy tắc xác nhận `2/3` | Bao phủ & Tốc độ phát hiện | **Session Recall `100%` — `5/5` họ mới** · **`0/16` phiên lành tính báo nhầm** · **`EDR@3 = 100%`** · **`EDS = 0,8800`** |
| **Kịch bản 2: Ngăn chặn thời gian thực**<br>Máy ảo Windows x64 · kho `1.000` tệp mồi | **Conti** | Xác nhận **`Tick 2`** · Độ trễ chặn **`0,82 ms`** · Bảo vệ **`966 / 1.000` tệp — `96,60%`** theo SHA-256 |
| **Kịch bản 2: Ngăn chặn thời gian thực**<br>Máy ảo Windows x64 · kho `1.000` tệp mồi | **LockBit** | Xác nhận **`Tick 3`** · Tổng phản ứng **`1,79 s`** · Bảo vệ **`753 / 1.000` tệp — `75,30%`** theo SHA-256 |

---

## 4. Kiến trúc hệ thống

```mermaid
%%{init: {'flowchart': {'curve': 'stepAfter'}}}%%
flowchart LR
    subgraph Kernel["Ring 0 — MinifilterDriver · RansomAgent.sys"]
        FM["Filter Callbacks: CREATE, READ, WRITE, SET_INFO"]
        PM["ProcessManager: PID -> GID & gBlacklistHead"]
        ENT["Entropy: 64KB IEEE-754 FastLog2"]
        KQ["Kernel FIFO 2.048 & CommWorkerThread"]
        FM --> PM --> ENT --> KQ
    end

    subgraph Agent["Ring 3 Native — UserAgent · RansomAgent.exe"]
        DL["DriverListener: FilterGetMessage & FilterSendMessage"]
        EQ["EventQueue: Ring Buffer 32.768"]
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
        WM["WindowManager · 3 cửa sổ"]
        FE["FeatureExtractor · 50 đặc trưng"]
        PR["Predictor · Random Forest θ=0,65 & Quy tắc 2/3"]
        RS["ProcessResponder · Tự bảo vệ & 2 lớp chặn"]
        CC["ControlClient · RCTL 16B"]
        PS -->|"Named Pipe RAGT"| PC --> PT --> WM --> FE --> PR --> RS --> CC
    end

    KQ -->|"Port \RansomAgentPort"| DL
    CC -.->|"Control Pipe RCTL"| CS
    DL -.->|"CMD_BLOCK_GID"| PM
```

---

## 5. Cơ chế hoạt động

```mermaid
sequenceDiagram
    participant K as RansomAgent.sys
    participant A as RansomAgent.exe
    participant E as RealtimeEngine
    participant R as ProcessResponder

    K-->>A: IRP_RECORD 1.069B — I/O & Vòng đời PID/GID
    A-->>E: Named Pipe RAGT — lô tối đa 64 bản ghi
    E->>E: Gom theo GID -> Đủ 10 đường dẫn mới -> Phát Tick
    E->>E: Trích xuất 50 đặc trưng -> Chấm điểm Random Forest θ = 0,65
    alt Thỏa quy tắc 2/3 với notify = True lần đầu
        E->>R: Kích hoạt phản ứng & kiểm tra chốt tự bảo vệ
        R->>A: Khung RCTL 16B — CMD_BLOCK_GID
        A->>K: FilterSendMessage — CMD_BLOCK_GID
        K->>K: Đưa GID vào gBlacklistHead -> STATUS_ACCESS_DENIED
        opt Chế độ terminate hoặc chọn [T] ở interactive
            R->>R: Đối chiếu QueryFullProcessImageNameW -> TerminateProcess
        end
    end
```

### Luồng quyết định phát hiện và phản ứng hai lớp

```mermaid
%%{init: {'flowchart': {'curve': 'stepAfter'}}}%%
flowchart LR
    IO["I/O theo GID"] --> TICK["Đủ 10 đường dẫn mới · 3 cửa sổ"]
    TICK --> ML["50 đặc trưng · Random Forest"]
    ML --> RULE{"P ≥ 0,65 & 2/3 tick?"}

    RULE -- "Không" --> CONT["Tiếp tục giám sát"]
    RULE -- "Có" --> GUARD{"Tiến trình bảo vệ?"}

    GUARD -- "Có" --> SKIP["Bỏ qua chặn"]
    GUARD -- "Không" --> MODE{"--mode"}

    MODE -- "alert" --> M1["Chỉ cảnh báo"]
    MODE -- "block" --> M2["Lớp 1 · Khóa I/O nhân"]
    MODE -- "interactive" --> M3["Lớp 1 · Khóa I/O · Hỏi T/U/K"]
    MODE -- "terminate" --> M4["Lớp 1 · Khóa I/O · Lớp 2 · Diệt PID"]
```

---

## 6. Quy trình Học máy

### Tập huấn luyện

| Lớp dữ liệu | Số phiên | Số ticks | Tỷ lệ | Thành phần chính |
| :--- | ---: | ---: | ---: | :--- |
| **Lành tính** | 26 | 3.452 | 57,0% | Văn phòng, ảnh, lập trình, biên dịch, 7-Zip AES-256, `pip`/`venv`, sao lưu, cài đặt `Git`, `Node.js`, `Python`, `VLC`, `Notepad++`, gỡ cài đặt |
| **Ransomware** | 12 | 2.605 | 43,0% | `7` họ: **Akira**, **Cerber**, **Conti**, **Jigsaw**, **LockBit**, **Locky**, **Ryuk** |
| **Tổng cộng** | **38** | **6.057** | **100,0%** | File: `Data/Processed/dataset.csv` · GID tại [`target_gids.json`](Data/Metadata/target_gids.json) |

### Tập kiểm thử độc lập

| Lớp dữ liệu | Số phiên | Số ticks | Tỷ lệ | Thành phần chính |
| :--- | ---: | ---: | ---: | :--- |
| **Lành tính** | 16 | 3.034 | 70,8% | Trình duyệt, 7-Zip, giải nén WinRAR, cài đặt **LibreOffice**, **VS Code**, gỡ cài đặt, sao lưu, biên dịch, hỗn hợp dài |
| **Ransomware chưa từng thấy** | 5 | 1.250 | 29,2% | `5` họ mới hoàn toàn: **Babuk**, **Maze**, **Phobos**, **Thanos**, **WannaCry** |
| **Tổng cộng** | **21** | **4.284** | **100,0%** | File: `Data/Processed/test_dataset.csv` |

![Phân bố số lượng tick trên tập huấn luyện và tập kiểm thử](Reports/Figures/dataset_tick_distribution.png)

### Phân bố đặc trưng & Lựa chọn mô hình

Bộ **50 đặc trưng** trên 3 tầng cửa sổ gồm `23` Short, `8` Medium và `19` Long; mô hình **Random Forest** tối ưu chọn qua OOF 5-fold × 5 hạt giống với cấu hình `n_estimators = 300`, `max_depth = None`, `min_samples_split = 2`, `min_samples_leaf = 2`, `max_features = 'log2'`, `class_weight = 'balanced'` tại ngưỡng **`θ = 0,65`**:

![Phân bố 4 đặc trưng chủ lực giữa Lành tính và Ransomware](Reports/Figures/feature_distributions.png)

![Biến thiên chỉ số theo ngưỡng và điểm chọn tối ưu](Reports/Figures/threshold_selection.png)

![15 đặc trưng quan trọng nhất của mô hình Random Forest](Reports/Figures/feature_importance.png)

---

## 7. Kết quả thực nghiệm

### 7.1. Đánh giá Offline

| Chỉ số | Trung bình OOF 5×5 · `6.057` ticks | Tập Test độc lập · `4.284` ticks |
| :--- | ---: | ---: |
| **Accuracy** | 99,31% | **99,72%** |
| **Precision** | 100,00% | **100,00%** |
| **Recall mức tick** | 98,39% | **99,04%** |
| **F1-score** | 99,19% | **99,52%** |
| **FPR mức tick** | 0,00% | **0,00%** |
| **TP / FP / FN / TN** | 2.563,0 / 0,0 / 42,0 / 3.452,0 | **1.238 / 0 / 12 / 3.034** |
| **ROC-AUC / PR-AUC** | 0,9982 · Mean CV 0,9993 / 0,9981 | **0,99993 / 0,99984** |
| **Session Recall** | 100,0% — `12/12` phiên · `7` họ | **100,0% — `5/5` họ Unseen** |
| **Phiên lành tính xác nhận nhầm** | 0,0 · `max = 0` | **0 / 16 · `0` alerts, `0` confirms** |
| **Macro / Worst Session Tick Recall** | 98,12% / 90,40% | **99,04% / 96,40%** |
| **EDR@3 / EDR@5 / EDR@10** | — / 83,33% / — | **100,0% / 100,0% / 100,0%** |
| **EDS với α = 0,8** | 0,7220 | **0,8800** |

![Xác suất dự đoán trung bình và kết quả xác nhận trên 21 phiên tập kiểm thử](Reports/Figures/test_session_scores.png)

### 7.2. Đánh giá Realtime

| Mẫu ransomware | Nhóm `GID` | Tick xác nhận | Thời gian phát hiện | Độ trễ thực thi chặn | Tổng phản ứng | Tệp bị ảnh hưởng | Tỷ lệ bảo vệ SHA-256 |
| :--- | :---: | :---: | ---: | ---: | ---: | ---: | ---: |
| **Conti** | `GID = 85` | **Tick 2** | 7,42 s | **0,82 ms** | 7,42 s | 34 / 1.000 | **96,60%** |
| **LockBit** | `GID = 3` | **Tick 3** | 1,40 s | 384,09 ms | **1,79 s** | 247 / 1.000 | **75,30%** |

---

## 8. Cấu trúc dự án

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
└── README.md
```

| Module | Vai trò chính |
| :--- | :--- |
| `MinifilterDriver/` | Trình điều khiển Minifilter tầng nhân viết bằng C17 và WDK: chặn bắt I/O tệp, tính Shannon Entropy 64KB, quản lý cây tiến trình `GID` và khóa I/O tại nhân |
| `UserAgent/` | Tiến trình trung gian `RansomAgent.exe` viết bằng C thuần: nhận sự kiện từ nhân qua Filter Port, ghi CSV ở chế độ `--collect` và mở song song 2 Named Pipe `RAGT`, `RCTL` ở chế độ `--monitor` |
| `Src/Core`, `Src/Data`, `Src/Features` | Cấu hình chung, làm sạch log theo `target_gids.json`, quản lý 3 tầng cửa sổ trượt và trích xuất 50 đặc trưng hành vi |
| `Src/Models`, `Src/Training` | Mô hình Random Forest, quy tắc xác nhận `2/3`, chia OOF 5-fold × 5 hạt giống gom nhóm lai, tối ưu ngưỡng và tính chỉ số phát hiện sớm |
| `Src/Realtime/` | Động cơ giám sát thời gian thực, kết nối kênh sự kiện `RAGT`, kênh điều khiển `RCTL` và bộ phản ứng ngăn chặn hai lớp kèm chốt tự bảo vệ |
| `DataCollections/` | Bộ sinh kho tệp mồi đa định dạng `FileGenerator` và mô phỏng tác vụ người dùng sạch `WorkloadSimulator` trong sandbox |
| `Scripts/` | Kịch bản biên dịch `build_driver.ps1`, `build_agent.ps1`, tiện ích `Run.py` và công cụ đo toàn vẹn SHA-256 `MeasureDamage.py` |
| `Notebooks/` | 4 sổ tay tái lập toàn bộ pipeline làm sạch, trích xuất đặc trưng, huấn luyện và đánh giá tập kiểm thử độc lập |
| `Models/` & `Reports/` | Lưu mô hình Random Forest đã đóng gói cùng bảng kết quả đánh giá CSV và bộ biểu đồ trực quan |

---

## 9. Hướng dẫn cài đặt & sử dụng

### Yêu cầu môi trường

- **Hệ điều hành:** Windows 10/11 64-bit, bật `bcdedit /set testsigning on` trong máy ảo để nạp driver ký thử nghiệm.
- **Python:** Python 3.11 x64.
- **Công cụ biên dịch:** Visual Studio MSVC và Windows 11 WDK.

### 1. Cài đặt môi trường Python

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Biên dịch Driver & UserAgent khi cần xây dựng lại

```powershell
# Biên dịch Minifilter Driver -> MinifilterDriver\bin\RansomAgent.sys
.\Scripts\build_driver.ps1

# Biên dịch UserAgent -> UserAgent\bin\RansomAgent.exe
.\Scripts\build_agent.ps1
```

### 3. Nạp Driver & Chạy giám sát, ngăn chặn thời gian thực

Mở **2 cửa sổ PowerShell với quyền Administrator** trên cùng một tài khoản:

```powershell
# Cửa sổ 1 — Nạp Minifilter và khởi chạy UserAgent chế độ giám sát kèm kênh điều khiển RCTL
fltmc load RansomAgent
.\UserAgent\bin\RansomAgent.exe --monitor
```

```powershell
# Cửa sổ 2 — Khởi chạy bộ suy luận ML & phản ứng ngăn chặn
# Chọn một trong 4 chế độ: alert | block | interactive | terminate
.\.venv\Scripts\python.exe -m Src.Realtime --mode terminate --show-ticks

# Gỡ chặn một GID đang bị khóa ở chế độ block khi cần
.\.venv\Scripts\python.exe -m Src.Realtime --unblock <GID>
```

### 4. Sinh tệp mồi, thu log & đo toàn vẹn SHA-256 trong Sandbox

```powershell
# Tạo kho 1.000 tệp mồi đa định dạng
.\.venv\Scripts\python.exe -m DataCollections.FileGenerator.Main --count 1000 --profile general --size balanced --layout deep --session test_block

# Chụp baseline SHA-256 trước khi thử nghiệm
.\.venv\Scripts\python.exe Scripts\MeasureDamage.py snapshot

# Thu log hành vi CSV phục vụ huấn luyện
.\UserAgent\bin\RansomAgent.exe --collect ten_phien.csv

# Đối chiếu tỷ lệ tệp nguyên vẹn sau khi chặn
.\.venv\Scripts\python.exe Scripts\MeasureDamage.py verify
```

### 5. Train mô hình và đánh giá offline

Chạy tuần tự 4 notebook trong thư mục `Notebooks/`:

1. `CleanRawData.ipynb` — Lọc nhiễu và trích GID mục tiêu theo `Data/Metadata/target_gids.json`.
2. `FeatureExtractor.ipynb` — Cắt tick và trích xuất 50 đặc trưng ra `Data/Processed/`.
3. `TrainModels.ipynb` — Chạy OOF 5-fold nhân 5 hạt giống, chọn cấu hình tối ưu và xuất `Models/random_forest.joblib`.
4. `EvaluateModels.ipynb` — Đánh giá độc lập trên 21 phiên kiểm thử và sinh báo cáo, biểu đồ trong `Reports/`.
