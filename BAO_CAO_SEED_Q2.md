# Ảnh hưởng của tài khoản xuất phát (seed) đến kết quả Q2

## 1. Câu hỏi và trả lời ngắn

**Câu hỏi:** Q2 ban đầu chỉ được đo với một tài khoản xuất phát. Kết luận so sánh Neo4j và PostgreSQL có còn đúng khi chọn tài khoản khác không?

**Trả lời:** Có, trong phạm vi đã thử. Với 18 seed thuộc bốn nhóm bậc khác nhau, PostgreSQL có p50 thấp hơn Neo4j ở cả 36 ca, nhanh hơn khoảng 1,8 đến 6,5 lần. Seed làm thay đổi rất mạnh **độ trễ tuyệt đối** (từ khoảng 2 ms đến hơn 9 giây) và làm thay đổi **mức chênh lệch**, nhưng không làm đổi hệ nào nhanh hơn.

## 2. Vì sao cần thử nhiều seed

Q2 tìm các tài khoản đến được từ seed sau 1 đến k bước chuyển tiền. Khối lượng công việc vì thế phụ thuộc vào vị trí của seed trong đồ thị.

Seed gốc, tài khoản `100428660` của ngân hàng `70`, là một trường hợp cực trị. Trong cửa sổ 48 giờ, nó chuyển tiền trực tiếp đến 14.230 tài khoản khác nhau, nhiều nhất trong 253.329 tài khoản có chuyển tiền cho tài khoản khác. Trong khi đó, 64,9% số tài khoản này chỉ có đúng một tài khoản đích. Chỉ dùng seed gốc thì chưa đủ cơ sở để nói về các tài khoản thông thường.

## 3. Cách thực hiện

**Chọn seed.** Bậc của một tài khoản là số tài khoản đích trực tiếp khác nhau trong 48 giờ, không tính tự chuyển. Ba nhóm đầu được lấy ngẫu nhiên với hạt giống cố định 42; nhóm hub lấy ba tài khoản có bậc lớn nhất.

| Nhóm | Bậc | Số tài khoản trong nhóm bậc | Tỷ lệ | Số seed |
|---|---|---|---|---|
| Thấp | 1 | 164.408 | 64,9% | 5 |
| Trung bình | 2–4 | 73.551 | 29,0% | 5 |
| Cao | từ 8, trừ hub | 3.789 | 1,5% | 5 |
| Hub | 14.230; 8.846; 1.776 | 3 | dưới 0,01% | 3 |

Nhóm bậc 5–7 (11.578 tài khoản, 4,6%) không được lấy mẫu.

**Ca thử nghiệm.** Mỗi seed chạy với k = 3 và k = 12, tổng cộng 36 ca. Tất cả dùng cửa sổ 48 giờ, từ 2022-09-01 đến trước 2022-09-03. Cửa sổ 1 giờ không được dùng vì phần lớn tài khoản thông thường không có đích nào trong khoảng đó.

**Đo.** PostgreSQL 16.8 và Neo4j Community 5.26.5 chạy trên Docker, mỗi container 1 CPU và 4 GB RAM, mỗi thời điểm chỉ một hệ hoạt động. Mỗi ca có 5 lượt làm nóng và 15 lượt đo, thứ tự các ca được xáo trộn. Độ trễ là thời gian phía client, tính đến khi đọc hết kết quả.

**Kiểm tra tính đúng.** Ở cả 36 ca, hai hệ trả về cùng một tập tài khoản. Số tài khoản cũng khớp với phép duyệt theo chiều rộng tính độc lập từ file CSV. Tất cả các lượt đo đều thành công, không có timeout.

## 4. Kết quả

### 4.1. Theo nhóm seed

Độ trễ là trung vị của các p50 trong nhóm. Cột cuối là trung vị của tỷ lệ p50 PostgreSQL / p50 Neo4j tính riêng cho từng seed, kèm khoảng min–max. Giá trị nhỏ hơn 1 nghĩa là PostgreSQL nhanh hơn.

| Nhóm | k | Số tài khoản tìm được | PostgreSQL (ms) | Neo4j (ms) | Tỷ lệ PG/Neo4j |
|---|---|---|---|---|---|
| Thấp | 3 | 1–6 | 2,5 | 5,9 | 0,39 (0,33–0,47) |
| Thấp | 12 | 1–8 | 2,5 | 7,0 | 0,34 (0,31–0,41) |
| Trung bình | 3 | 2–4 | 2,7 | 6,9 | 0,39 (0,31–0,43) |
| Trung bình | 12 | 2–4 | 2,4 | 6,6 | 0,35 (0,28–0,55) |
| Cao | 3 | 24–91 | 3,1 | 11,6 | 0,26 (0,23–0,29) |
| Cao | 12 | 26–347 | 4,6 | 17,8 | 0,26 (0,17–0,32) |
| Hub | 3 | 5.475–46.952 | 328,7 | 1.712,5 | 0,17 (0,15–0,19) |
| Hub | 12 | 8.164–105.351 | 1.466,7 | 4.620,1 | 0,32 (0,20–0,34) |

### 4.2. Các seed hub

| Tài khoản (ngân hàng 70) | Bậc | k | Số tài khoản tìm được | PostgreSQL p50 / p95 (ms) | Neo4j p50 / p95 (ms) | Tỷ lệ PG/Neo4j |
|---|---|---|---|---|---|---|
| `100428660` (seed gốc) | 14.230 | 3 | 46.952 | 559 / 596 | 3.212 / 4.935 | 0,17 |
| `100428660` (seed gốc) | 14.230 | 12 | 105.351 | 3.192 / 3.364 | 9.415 / 11.360 | 0,34 |
| `1004286A8` | 8.846 | 3 | 28.011 | 329 / 375 | 1.712 / 2.950 | 0,19 |
| `1004286A8` | 8.846 | 12 | 57.572 | 1.467 / 1.575 | 4.620 / 6.622 | 0,32 |
| `100428978` | 1.776 | 3 | 5.475 | 75 / 87 | 492 / 716 | 0,15 |
| `100428978` | 1.776 | 12 | 8.164 | 180 / 208 | 891 / 1.192 | 0,20 |

## 5. Phân tích

**Độ trễ đi theo kích thước vùng đến được, không chỉ theo k.** Với nhóm thấp và trung bình, tăng k từ 3 lên 12 gần như không đổi độ trễ, vì đường chuyển tiền đã kết thúc sau vài bước. Với hub, cùng thay đổi đó làm số tài khoản tìm được tăng 1,5 đến 2,2 lần và độ trễ tăng rõ rệt.

**Ở seed bậc nhỏ, phép đo chủ yếu phản ánh chi phí cố định.** Với nhóm thấp và trung bình, kế hoạch thực thi cho thấy PostgreSQL chỉ mất dưới 0,4 ms để chạy truy vấn, trong khi phía client đo được 2,2–2,9 ms. Phần còn lại nằm ngoài khâu thực thi, như lập kế hoạch và truyền kết quả. Vì vậy, chênh lệch ở hai nhóm này không nên được hiểu là chênh lệch tốc độ duyệt đồ thị. Nhóm hub cho thông tin về việc duyệt rõ hơn.

**Ở hub, lợi thế của PostgreSQL giảm khi k tăng.** Với seed gốc, tăng k từ 3 lên 12 làm độ trễ PostgreSQL tăng 5,7 lần, còn Neo4j tăng 2,9 lần. Kế hoạch thực thi gợi ý lý do:

- PostgreSQL loại trùng theo cặp (tài khoản, độ sâu), nên một tài khoản có thể được mở rộng lại ở nhiều độ sâu. Tại k = 12, truy vấn đệ quy sinh 472.165 dòng cho 105.351 tài khoản, tức khoảng 4,5 dòng mỗi tài khoản. Tại k = 3, con số này chỉ khoảng 1,2.
- Neo4j dùng toán tử `VarLengthExpand(Pruning,BFS,All)`, có cắt tỉa khi duyệt. Số lần truy cập dữ liệu (db hits) tăng 2,7 lần, gần với mức tăng độ trễ.

Dù vậy, đến k = 12 PostgreSQL vẫn nhanh hơn ở cả ba hub.

## 6. Độ lặp lại và giới hạn

- **Độ lặp lại.** Toàn bộ 36 ca được đo hai lần, đảo thứ tự hai hệ. PostgreSQL có p50 thấp hơn ở 36/36 ca trong cả hai lần. Báo cáo dùng số liệu lần hai, vì lần đầu máy chuyển sang chế độ ngủ giữa một lượt đo của PostgreSQL. Tỷ lệ PG/Neo4j nằm trong khoảng 0,16–0,41 ở lần một và 0,15–0,55 ở lần hai.
- **Tỷ lệ của từng ca chưa ổn định.** Ví dụ, ca `100428978` với k = 12 cho tỷ lệ 0,34 ở lần một và 0,20 ở lần hai. Nên dùng kết quả để nói về xu hướng, không dùng như hằng số chính xác.
- **Cỡ mẫu nhỏ.** Mỗi nhóm chỉ có 3–5 seed, nên đây là kết quả mô tả, chưa phải kiểm định thống kê.
- **Phạm vi.** Kết quả áp dụng cho bộ HI-Small, cửa sổ 48 giờ, truy vấn và chỉ mục của dự án, trên cấu hình 1 CPU và 4 GB RAM. Cấu hình khác có thể cho tỷ lệ khác.

## 7. Kết luận

Kết luận PostgreSQL nhanh hơn Neo4j ở Q2 không phải do riêng seed gốc tạo ra: xu hướng này giữ nguyên ở cả 18 seed đã thử. Tuy nhiên, seed gốc là hub lớn nhất, nên độ trễ của nó thể hiện trường hợp nặng, không đại diện cho tài khoản thông thường. Khi trình bày Q2, cần nêu kèm bậc của seed và số tài khoản tìm được.

## Phụ lục: chạy lại

Sau khi nạp dữ liệu theo README, tạo ca và tổng hợp bằng `q2_seeds.py`:

```bash
python q2_seeds.py generate    # tạo cases-q2-seeds.json
# chạy runner.py verify và benchmark cho từng hệ với --cases cases-q2-seeds.json
python runner.py summarize
python q2_seeds.py report      # q2_seeds_by_seed.csv và q2_seeds_by_group.csv
```
