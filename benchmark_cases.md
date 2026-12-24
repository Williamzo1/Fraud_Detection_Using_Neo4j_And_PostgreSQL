# Đặc tả ca thử nghiệm: Neo4j vs PostgreSQL trên IBM AML-Data (HI-Small)

Tài liệu này mô tả các ca cần chạy, để giao cho Claude Code thực thi. Phần A là 22 ca gốc của báo cáo. Phần B là các ca bổ sung (tùy chọn) để tách nguyên nhân chênh lệch hiệu năng.

> **Các chỗ đánh dấu `TODO`** là thông tin báo cáo chưa ghi rõ. Hãy điền hoặc xác nhận trước khi chạy.

---

## 0. Môi trường

| Mục | Giá trị |
|---|---|
| Neo4j | Docker image `neo4j:5.26.5` |
| PostgreSQL | Docker image `postgres:16.8` |
| Nền tảng | Docker Compose trên WSL2 |
| Giới hạn CPU/RAM mỗi container | `TODO` |
| Neo4j heap / page cache / bản (Community hay Enterprise) | `TODO` |
| PostgreSQL `shared_buffers` / `work_mem` / `max_parallel_workers_per_gather` / `jit` | `TODO` |
| Timeout mỗi truy vấn (giống nhau cho hai hệ) | `TODO` (ví dụ 300 s) |

**Ghi lại toàn bộ giá trị trên vào file kết quả** (lấy bằng `SHOW SETTINGS` / `CALL dbms.listConfig()` và `SELECT name, setting FROM pg_settings`).

## 1. Dữ liệu

- Nguồn: `HI-Small_accounts.csv`, `HI-Small_Trans.csv` (IBM AML-Data).
- Sau ETL: 518.581 tài khoản, 5.078.345 giao dịch. Kiểm tra lại hai con số này sau khi nạp trên **cả hai hệ**.
- Lược đồ chuẩn hóa: `accounts(acc_key, bank_id, account_id, bank_name, entity_id, entity_name)` và `transfers(txn_id, src_key, dst_key, ts, amount_paid, currency, amount_received, recv_currency, payment_format, is_laundering)`.
- Neo4j: nút `:Account` (thuộc tính như bảng `accounts`), quan hệ `:TRANSFER` từ `src_key` đến `dst_key` (thuộc tính như bảng `transfers`, `ts` kiểu `localdatetime`).

## 2. Lược đồ và chỉ mục

### Neo4j

```cypher
CREATE CONSTRAINT account_key IF NOT EXISTS
FOR (a:Account) REQUIRE a.acc_key IS UNIQUE;

CREATE INDEX transfer_currency_ts_amount IF NOT EXISTS
FOR ()-[r:TRANSFER]-() ON (r.currency, r.ts, r.amount_paid);

CREATE INDEX transfer_ts IF NOT EXISTS
FOR ()-[r:TRANSFER]-() ON (r.ts);

// Chờ chỉ mục ONLINE trước khi đo
CALL db.awaitIndexes(600);
```

### PostgreSQL

```sql
CREATE TABLE accounts (
  acc_key     bigint PRIMARY KEY,
  bank_id     text NOT NULL,
  account_id  text NOT NULL,
  bank_name   text,
  entity_id   text,
  entity_name text,
  UNIQUE (bank_id, account_id)
);

CREATE TABLE transfers (
  txn_id          text PRIMARY KEY,
  src_key         bigint NOT NULL REFERENCES accounts(acc_key),
  dst_key         bigint NOT NULL REFERENCES accounts(acc_key),
  ts              timestamp NOT NULL,
  amount_paid     double precision NOT NULL,
  currency        text NOT NULL,
  amount_received double precision NOT NULL,
  recv_currency   text NOT NULL,
  payment_format  text NOT NULL,
  is_laundering   boolean NOT NULL
);

CREATE INDEX transfers_currency_ts_amt
  ON transfers (currency, ts, amount_paid) INCLUDE (txn_id);
CREATE INDEX transfers_src_ts
  ON transfers (src_key, ts) INCLUDE (dst_key, txn_id);
CREATE INDEX transfers_cycle_start
  ON transfers (ts, src_key, dst_key) INCLUDE (txn_id) WHERE src_key < dst_key;
CREATE INDEX transfers_cycle_close
  ON transfers (src_key, dst_key, ts) INCLUDE (txn_id);

-- Cập nhật thống kê và visibility map (để Index Only Scan có Heap Fetches = 0)
VACUUM ANALYZE accounts;
VACUUM ANALYZE transfers;
```

## 3. Truy vấn

### Q1: Lọc giao dịch vượt ngưỡng theo tiền tệ và khoảng thời gian

```cypher
// Neo4j
MATCH ()-[r:TRANSFER {currency: $currency}]->()
WHERE r.ts >= localdatetime($t0)
  AND r.ts <  localdatetime($t1)
  AND r.amount_paid > $threshold
RETURN r.txn_id
```

```sql
-- PostgreSQL
SELECT txn_id
FROM transfers
WHERE currency = %(currency)s
  AND ts >= %(t0)s
  AND ts <  %(t1)s
  AND amount_paid > %(threshold)s
```

### Q2: Tập tài khoản đích trong 1..k bước có hướng

`{K}` được thay bằng số nguyên k trong câu Cypher (độ dài đường đi biến đổi không nhận tham số).

```cypher
// Neo4j
MATCH (a:Account {acc_key: $seed})
MATCH (a)-[rs:TRANSFER*1..{K}]->(b:Account)
WHERE b <> a
  AND all(r IN rs WHERE r.ts >= localdatetime($t0)
                       AND r.ts <  localdatetime($t1))
RETURN DISTINCT b.acc_key
```

```sql
-- PostgreSQL
WITH RECURSIVE walk(dst, depth) AS (
  SELECT %(seed)s::bigint, 0
  UNION
  SELECT t.dst_key, w.depth + 1
  FROM walk w JOIN transfers t ON t.src_key = w.dst
  WHERE w.depth < %(k)s
    AND t.ts >= %(t0)s
    AND t.ts <  %(t1)s
    AND t.dst_key <> %(seed)s
    AND t.dst_key <> t.src_key
)
SELECT DISTINCT dst
FROM walk
WHERE depth > 0
```

### Q3: Chu trình ba cạnh a → b → c → a

```cypher
// Neo4j
MATCH (a:Account)-[x:TRANSFER]->(b:Account)-[y:TRANSFER]->(c:Account)-[z:TRANSFER]->(a)
WHERE x.ts >= localdatetime($t0) AND x.ts < localdatetime($t1)
  AND y.ts >= localdatetime($t0) AND y.ts < localdatetime($t1)
  AND z.ts >= localdatetime($t0) AND z.ts < localdatetime($t1)
  AND a.acc_key < b.acc_key
  AND a.acc_key < c.acc_key
  AND b <> c
RETURN x.txn_id, y.txn_id, z.txn_id
```

```sql
-- PostgreSQL
SELECT x.txn_id, y.txn_id, z.txn_id
FROM transfers x
JOIN transfers y
  ON y.src_key = x.dst_key
 AND y.ts >= %(t0)s AND y.ts < %(t1)s
 AND y.dst_key > x.src_key
 AND y.dst_key <> x.dst_key
JOIN transfers z
  ON z.src_key = y.dst_key
 AND z.dst_key = x.src_key
 AND z.ts >= %(t0)s AND z.ts < %(t1)s
WHERE x.src_key < x.dst_key
  AND x.ts >= %(t0)s AND x.ts < %(t1)s
```

## 4. Quy ước tham số

- Cửa sổ thời gian nửa mở `[t0, t1)`, thời gian không gắn múi giờ.
- `t0 = 2022-09-01 00:00:00` cho mọi cửa sổ. **`TODO`: báo cáo chỉ ghi rõ mốc này cho cửa sổ 1h; xác nhận lại cho 12h, 24h và 48h.**

| Cửa sổ | t0 | t1 |
|---|---|---|
| 1h | 2022-09-01 00:00:00 | 2022-09-01 01:00:00 |
| 12h | 2022-09-01 00:00:00 | 2022-09-01 12:00:00 |
| 24h | 2022-09-01 00:00:00 | 2022-09-02 00:00:00 |
| 48h | 2022-09-01 00:00:00 | 2022-09-03 00:00:00 |

- `amount_paid` và `threshold` đều là số thực 64-bit.
- Seed của Q2 nhập ở dạng `(bank_id, account_id)` và **được ánh xạ sang `acc_key` trước khi bắt đầu đo**, trên từng hệ:

> **Seed đúng là `70 / 100428660` (acc_key 172075), không phải `3208 / 8000F4580` như báo cáo đang ghi.** Đã đối chiếu: số tài khoản đích của cả 14 ca Q2 trong báo cáo chỉ khớp với seed `70 / 100428660`. Seed `3208 / 8000F4580` chỉ có 3 giao dịch chuyển đi trên toàn bộ dữ liệu. Kiểm tra lại: q2-1h-k1 phải ra 1.329 đích, q2-48h-k12 phải ra 105.351 đích.
>
> **Dùng Q2 không ràng buộc thứ tự thời gian** (`queries/Q2.*`).
>
> **Q3 trên Neo4j:** bản dùng cho báo cáo có `USING INDEX x:TRANSFER(ts)` và `USING INDEX y:TRANSFER(ts)`. Giữ nguyên gợi ý này khi chạy lại phần A; chạy thêm một bản bỏ gợi ý như một ca bổ sung.

```sql
SELECT acc_key FROM accounts WHERE bank_id = '70' AND account_id = '100428660';
```
```cypher
MATCH (a:Account {bank_id: '70', account_id: '100428660'}) RETURN a.acc_key;
```

## 5. Phần A: 22 ca gốc

```yaml
q1_fixed: { currency: "US Dollar", threshold: 1000 }
q2_fixed: { seed_bank_id: "70", seed_account_id: "100428660" }   # acc_key 172075; bao cao dang ghi nham 3208 / 8000F4580

cases:
  # Q1: 4 ca
  - { id: q1-1h,      query: Q1, window: 1h }
  - { id: q1-12h,     query: Q1, window: 12h }
  - { id: q1-24h,     query: Q1, window: 24h }
  - { id: q1-48h,     query: Q1, window: 48h }

  # Q2: 14 ca
  - { id: q2-1h-k1,   query: Q2, window: 1h,  k: 1 }
  - { id: q2-1h-k2,   query: Q2, window: 1h,  k: 2 }
  - { id: q2-1h-k3,   query: Q2, window: 1h,  k: 3 }
  - { id: q2-1h-k6,   query: Q2, window: 1h,  k: 6 }
  - { id: q2-1h-k12,  query: Q2, window: 1h,  k: 12 }
  - { id: q2-12h-k3,  query: Q2, window: 12h, k: 3 }
  - { id: q2-12h-k6,  query: Q2, window: 12h, k: 6 }
  - { id: q2-12h-k12, query: Q2, window: 12h, k: 12 }
  - { id: q2-24h-k3,  query: Q2, window: 24h, k: 3 }
  - { id: q2-24h-k6,  query: Q2, window: 24h, k: 6 }
  - { id: q2-24h-k12, query: Q2, window: 24h, k: 12 }
  - { id: q2-48h-k3,  query: Q2, window: 48h, k: 3 }
  - { id: q2-48h-k6,  query: Q2, window: 48h, k: 6 }
  - { id: q2-48h-k12, query: Q2, window: 48h, k: 12 }

  # Q3: 4 ca
  - { id: q3-1h,      query: Q3, window: 1h }
  - { id: q3-12h,     query: Q3, window: 12h }
  - { id: q3-24h,     query: Q3, window: 24h }
  - { id: q3-48h,     query: Q3, window: 48h }
```

## 6. Quy trình đo

1. **Cô lập:** tại mỗi thời điểm chỉ một container chạy; dừng hẳn container của hệ còn lại.
2. **Làm nóng và đo lặp:** mỗi ca chạy 5 lượt làm nóng (không ghi) và 15 lượt đo. Thứ tự các ca được xáo trộn bằng hạt giống cố định (ghi hạt giống vào file kết quả).
3. **Đọc hết kết quả** trong mỗi lượt đo (Neo4j: `result.consume()` sau khi lặp hết các dòng; PostgreSQL: `fetchall()`), rồi mới dừng đồng hồ.
4. **Ghi hai loại thời gian** cho mỗi lượt:
   - Toàn trình phía client (đồng hồ quanh lời gọi truy vấn và đọc kết quả).
   - Phía server: Neo4j `result_available_after + result_consumed_after` trong summary; PostgreSQL lấy ở lượt chẩn đoán (bước 6).
5. **Timeout và lỗi:** áp cùng một timeout cho hai hệ. Mọi lượt thành công, timeout hay lỗi đều ghi vào nhật ký kèm thời gian thực tế, không bỏ qua lượt nào.
6. **Kế hoạch thực thi** chạy ở lượt riêng, không tính vào độ trễ: Neo4j `PROFILE`, PostgreSQL `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`. Lưu nguyên văn kế hoạch của từng ca.
7. **Kiểm tra tương đương đầu ra:** so sánh tập kết quả của hai hệ cho từng ca (Q1: tập `txn_id`; Q2: tập `acc_key` đích; Q3: tập bộ ba `txn_id`). Ghi số dòng và kết luận khớp hay không.
8. **Chỉ số:** từ các lượt thành công, tính p50, p95, IQR = p75 − p25 (nội suy tuyến tính tại vị trí (n − 1) × p), và S = p50 PG / p50 Neo4j.

**Đầu ra mong muốn:** một file CSV thô (mỗi lượt một dòng: hệ, ca, lượt, trạng thái, thời gian client, thời gian server, số dòng), một file tổng hợp theo ca, thư mục chứa kế hoạch thực thi, và file cấu hình môi trường.

---

## 7. Phần B: Ca bổ sung (tùy chọn) để tách nguyên nhân

Mỗi nhóm chỉ thay **một yếu tố** so với ca gốc. Dùng chung quy trình ở mục 6.

### B1. Đo ba mức cho Q1 và Q2 cửa sổ rộng (tách chi phí truyền kết quả)

Thay `RETURN ...` bằng đếm, giữ nguyên phần còn lại:

```cypher
// Q1-count (Neo4j): ... RETURN count(*)
// Q2-count (Neo4j): ... WITH DISTINCT b RETURN count(*)
```
```sql
-- Q1-count (PostgreSQL): SELECT count(*) FROM transfers WHERE ...
-- Q2-count (PostgreSQL): ... SELECT count(DISTINCT dst) FROM walk WHERE depth > 0
```

```yaml
  - { id: b1-q1-1h-count,      base: q1-1h,      variant: count }
  - { id: b1-q1-12h-count,     base: q1-12h,     variant: count }
  - { id: b1-q1-24h-count,     base: q1-24h,     variant: count }
  - { id: b1-q1-48h-count,     base: q1-48h,     variant: count }
  - { id: b1-q2-24h-k12-count, base: q2-24h-k12, variant: count }
  - { id: b1-q2-48h-k12-count, base: q2-48h-k12, variant: count }
```

Kiểm tra bằng PROFILE / EXPLAIN rằng toán tử tìm và lọc giống ca gốc.

### B2. Q2 với nhiều seed theo bậc

Chọn seed theo bậc ra trong cửa sổ 48h:

```sql
SELECT src_key, count(*) AS out_deg
FROM transfers
WHERE ts >= '2022-09-01' AND ts < '2022-09-03'
GROUP BY src_key;
```

Chia thành 3 nhóm: thấp (2–5 cạnh ra), trung bình (khoảng trung vị đến p90), cao (top 1%). Mỗi nhóm lấy ngẫu nhiên 5 seed (hạt giống cố định). Ghi lại cả tổng bậc ra của mỗi seed trên **toàn bộ dữ liệu**. Ghi luôn bậc của seed gốc `70 / 100428660` (168.672 giao dịch chuyển đi trên toàn bộ dữ liệu).

```yaml
  # 15 seed x cửa sổ {1h, 48h} x k {3, 12}
  - { id: b2-{seed}-{window}-k{k}, query: Q2, seed: <acc_key>, window: [1h, 48h], k: [3, 12] }
```

### B3. Q2 không có điều kiện thời gian

Bỏ toàn bộ điều kiện `ts` ở cả hai hệ. Thêm chỉ mục cho PostgreSQL trước khi chạy:

```sql
CREATE INDEX transfers_src ON transfers (src_key) INCLUDE (dst_key);
ANALYZE transfers;
```

```yaml
  # k nhỏ vì không có cửa sổ thời gian thì tập đích phình rất nhanh; ghi nhận ca timeout
  - { id: b3-seed0-k1, query: Q2-notime, seed: seed_goc, k: 1 }
  - { id: b3-seed0-k2, query: Q2-notime, seed: seed_goc, k: 2 }
  - { id: b3-seed0-k3, query: Q2-notime, seed: seed_goc, k: 3 }
  - { id: b3-seed0-k4, query: Q2-notime, seed: seed_goc, k: 4 }
  # lặp lại cho 1 seed bậc thấp và 1 seed bậc trung bình từ B2
```

### B4. Q3 với PostgreSQL không chạy song song

Chỉ chạy trên PostgreSQL, đặt trước truy vấn trong cùng phiên:

```sql
SET max_parallel_workers_per_gather = 0;
```

```yaml
  - { id: b4-q3-1h-noparallel,  base: q3-1h }
  - { id: b4-q3-12h-noparallel, base: q3-12h }
  - { id: b4-q3-24h-noparallel, base: q3-24h }
  - { id: b4-q3-48h-noparallel, base: q3-48h }
```

### B5. Q4: đường đi ngắn nhất giữa hai tài khoản

```cypher
// Neo4j
MATCH (a:Account {acc_key: $src}), (b:Account {acc_key: $dst})
MATCH p = shortestPath((a)-[:TRANSFER*..8]->(b))
RETURN length(p)
```

PostgreSQL không có toán tử đường đi ngắn nhất, và CTE đệ quy không dừng sớm được khi đã gặp đích. Vì vậy dùng hàm PL/pgSQL duyệt theo tầng (BFS một chiều), có tập đã thăm, và dừng ngay khi tầng mới chứa đích:

```sql
-- PostgreSQL: tạo hàm một lần trước khi đo
CREATE OR REPLACE FUNCTION shortest_path_len(p_src bigint, p_dst bigint, p_max int)
RETURNS int LANGUAGE plpgsql AS $$
DECLARE
  d int := 0;
  n int;
BEGIN
  IF p_src = p_dst THEN RETURN 0; END IF;
  CREATE TEMP TABLE IF NOT EXISTS sp_visited  (node bigint PRIMARY KEY);
  CREATE TEMP TABLE IF NOT EXISTS sp_frontier (node bigint PRIMARY KEY);
  CREATE TEMP TABLE IF NOT EXISTS sp_next     (node bigint PRIMARY KEY);
  TRUNCATE sp_visited, sp_frontier, sp_next;
  INSERT INTO sp_visited  VALUES (p_src);
  INSERT INTO sp_frontier VALUES (p_src);
  WHILE d < p_max LOOP
    d := d + 1;
    TRUNCATE sp_next;
    INSERT INTO sp_next
      SELECT DISTINCT t.dst_key
      FROM sp_frontier f
      JOIN transfers t ON t.src_key = f.node
      WHERE NOT EXISTS (SELECT 1 FROM sp_visited v WHERE v.node = t.dst_key);
    GET DIAGNOSTICS n = ROW_COUNT;
    IF n = 0 THEN RETURN NULL; END IF;                       -- không còn đỉnh mới
    IF EXISTS (SELECT 1 FROM sp_next WHERE node = p_dst) THEN
      RETURN d;                                              -- gặp đích, dừng sớm
    END IF;
    INSERT INTO sp_visited SELECT node FROM sp_next;
    TRUNCATE sp_frontier;
    INSERT INTO sp_frontier SELECT node FROM sp_next;
  END LOOP;
  RETURN NULL;                                               -- không có đường đi trong p_max bước
END $$;

-- Truy vấn đo
SELECT shortest_path_len(%(src)s, %(dst)s, 8);
```

> **Ghi chú cho người chạy:**
> - Chỉ mục `transfers_src_ts` (hoặc `transfers_src` của B3) hỗ trợ bước nối `t.src_key = f.node`.
> - Khi không có đường đi, Neo4j trả về **0 dòng**, còn PostgreSQL trả về **NULL**. Coi hai trường hợp này là tương đương khi so khớp đầu ra.
> - Neo4j `shortestPath` tìm **từ cả hai đầu**, còn hàm trên chỉ tìm **từ đầu nguồn**. Đây là khác biệt thuật toán cần ghi rõ trong báo cáo. Nếu muốn so sánh chặt hơn, có thể viết thêm bản PL/pgSQL tìm từ hai đầu.
> - Kiểm tra hai hệ trả cùng độ dài đường đi ngắn nhất cho mọi cặp.

Chọn cặp (src, dst): 10 cặp có đường đi độ dài 2–6 (lấy từ kết quả Q2 không lọc thời gian) và 3 cặp không có đường đi trong 8 bước.

```yaml
  - { id: b5-pair{i}, query: Q4, src: <acc_key>, dst: <acc_key>, max_len: 8 }
```

### B6. Đối chiếu với nhãn rửa tiền (không đo thời gian)

- Với 6 chu trình của `q3-48h`: đếm có bao nhiêu giao dịch trong mỗi chu trình mang `is_laundering = true`.
- Chọn 1–3 seed là tài khoản gửi của giao dịch có `is_laundering = true` trong cửa sổ 48h; chạy Q2 (k = 3, 6) và báo cáo tỷ lệ tài khoản đích có tham gia giao dịch rửa tiền.

### B7. Chạy lại các ca bất thường với nhiều lượt hơn

Chạy lại 30 lượt đo (thay vì 15). Bật GC log của JVM cho Neo4j trong đợt này.

```yaml
  - { id: b7-q3-12h,     base: q3-12h,     runs: 30 }
  - { id: b7-q2-1h-k6,   base: q2-1h-k6,   runs: 30 }
  - { id: b7-q2-12h-k3,  base: q2-12h-k3,  runs: 30 }
  - { id: b7-q2-12h-k6,  base: q2-12h-k6,  runs: 30 }
  - { id: b7-q2-24h-k3,  base: q2-24h-k3,  runs: 30 }
  - { id: b7-q2-24h-k6,  base: q2-24h-k6,  runs: 30 }
```
