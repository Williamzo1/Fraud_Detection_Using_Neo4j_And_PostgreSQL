# Tìm hiểu Neo4j và ứng dụng phát hiện gian lận giao dịch: so sánh với PostgreSQL

Mã nguồn thực nghiệm cho báo cáo cuối kỳ môn Hệ quản trị cơ sở dữ liệu, Trường Đại học Công nghệ, Đại học Quốc gia Hà Nội.

Pipeline nạp cùng một tập giao dịch vào PostgreSQL 16.8 và Neo4j Community 5.26.5, đối chiếu ID kết quả Q1–Q3, rồi đo từng hệ riêng.

| Truy vấn | Nội dung                                                                           |
| -------- | ---------------------------------------------------------------------------------- |
| Q1       | Lọc giao dịch vượt ngưỡng theo loại tiền tệ trong một cửa sổ thời gian             |
| Q2       | Tìm các tài khoản đến được từ một tài khoản xuất phát sau 1 đến k bước chuyển tiền |
| Q3       | Tìm chu trình chuyển tiền khép kín qua ba tài khoản                                |

## Giới thiệu nhóm

**Nhóm 17** · Giảng viên hướng dẫn: TS. Nguyễn Thị Cẩm Vân

| Thành viên           |
| -------------------- |
| Nguyễn Đình Công Huy |
| Nguyễn Tuấn Lâm      |
| Đào Mạnh Hải Long    |

## Tài liệu đính kèm

| Tài liệu           | Liên kết                                                                                                                                   |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------ |
| Báo cáo (PDF)      | https://drive.google.com/file/d/1H8lBBhASxtoGuTzcwTpzpcFDOQNw_h0a/view?usp=drive_link                                                      |
| Slide thuyết trình | https://docs.google.com/presentation/d/1ZUX050SeB2oOvsWFUy2xUVDkFwNEihgw/edit?usp=drive_link&ouid=105983348383165261002&rtpof=true&sd=true |

## Cấu trúc thư mục

```text
IMB_AML/
├── queries/                 # Q1, Q2, Q3 (.sql và .cypher)
├── tests/                   # Kiểm thử
├── fixtures/                # Dữ liệu mẫu nhỏ
├── ETL.py, ETL2.py          # Đổi tên cột file CSV gốc
├── prepare.py               # Chuẩn hóa dữ liệu
├── compose.yaml             # Container PostgreSQL và Neo4j
├── postgres.sql, postgres-index.sql
├── import-postgres.sh, import-neo4j.sh, loader.py
├── setup_q123_indexes.py, setup_q3_indexes.py
├── cases.json               # 22 ca thử nghiệm
├── benchmark_cases.md       # Mô tả ca thử nghiệm
├── runner.py, db.py         # Đối chiếu, benchmark, thu kế hoạch
├── Q1.ps1 … Q3-postgres.ps1 # Chạy riêng từng truy vấn
├── Benchmark-PowerShell.ps1, Collect-Plans-PowerShell.ps1
├── requirements.txt
└── .env.example             # Mẫu cấu hình
```

## Cách chạy

Cần: Ubuntu WSL2, Python 3.10+, Docker Desktop. Chạy tất cả trong cùng một terminal.

**1. Cài đặt**

```bash
git clone https://github.com/Williamzo1/Fraud_Detection_Using_Neo4j_And_PostgreSQL.git ~/IMB_AML
cd ~/IMB_AML
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # Mở .env và đổi hai mật khẩu
```

**2. Chuẩn bị dữ liệu**

Tải `HI-Small_accounts.csv` và `HI-Small_Trans.csv` từ [Kaggle](https://www.kaggle.com/datasets/ealtman2019/ibm-transactions-for-anti-money-laundering-aml), đặt vào thư mục dự án.

```bash
export EXPERIMENT_ID=hi-small-01 COMPOSE_PROJECT_NAME=aml-hi-small-01 PREPARED_DIR=./prepared
python ETL.py
python ETL2.py
python prepare.py HI-Small_accounts_renamed.csv HI-Small_Trans_renamed.csv "$PREPARED_DIR"
```

**3. Nạp dữ liệu**

```bash
bash import-postgres.sh
docker compose stop postgres
bash import-neo4j.sh
```

**4. Đối chiếu kết quả hai hệ**

```bash
python runner.py verify --dbms neo4j --timeout-ms 900000
docker compose stop neo4j
docker compose up -d --wait postgres
python runner.py verify --dbms postgres --timeout-ms 900000
```

**5. Benchmark** (5 lượt làm nóng, 15 lượt đo)

```bash
python runner.py benchmark --dbms postgres --timeout-ms 900000
python runner.py collect-plans --dbms postgres --timeout-ms 900000
docker compose stop postgres
docker compose up -d --wait neo4j
python runner.py benchmark --dbms neo4j --timeout-ms 900000
python runner.py collect-plans --dbms neo4j --timeout-ms 900000
python runner.py summarize
```

Kết quả nằm trong `results/hi-small-01/`, bảng tổng hợp là `summary.csv`. Muốn nạp lại từ đầu, đổi `EXPERIMENT_ID` và `COMPOSE_PROJECT_NAME` sang tên mới.

**Chạy riêng một truy vấn** (PowerShell, container đang chạy)

```powershell
powershell.exe -ExecutionPolicy Bypass -File .\Q1.ps1 -ContainerName aml-hi-small-01-neo4j-1
powershell.exe -ExecutionPolicy Bypass -File .\Q1-postgres.ps1 -ContainerName aml-hi-small-01-postgres-1
```

Thay `Q1` bằng `Q2` hoặc `Q3` để chạy truy vấn khác.
