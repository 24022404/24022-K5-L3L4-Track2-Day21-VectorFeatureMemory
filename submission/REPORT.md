# Báo cáo Lab 21: tra giao dịch tương tự trong luồng phê duyệt thẻ

Họ tên: Nguyễn Đức Minh · MSSV: 2A202603563 · Mã học viên (`--team`): 2A202603563

Máy đo: CPU AMD EPYC 7763 (GitHub Codespaces), số lõi 4, RAM 15 GiB, hệ điều hành Ubuntu 24.04.5 LTS, compose dùng: `compose.yaml` + `compose.small.yaml` (mỗi engine 2 lõi). Bộ sinh tải chạy cùng máy.

## Phần A: ngân sách SLO

**A1.** Bảng chia ngân sách 100 ms (các bước ngoài tra vector là giả định thiết kế, không phải số đo):

| Bước trong luồng phê duyệt | Ước lượng (ms) | Lý do |
|---|---:|---|
| Mạng và API gateway (đi và về) | 20 | Nhiều chặng giữa các dịch vụ |
| Xác thực, lấy thông tin thẻ và feature | 15 | Đọc theo khoá từ cache hoặc DB |
| Rule engine | 10 | Luật chạy trong bộ nhớ |
| Model chấm điểm | 15 | Suy luận trên ít feature |
| Ghi log quyết định | 5 | Phần còn lại ghi bất đồng bộ |
| Dự phòng | 10 | Retry, GC, dao động mạng |
| Tra vector | ≤ 25 (p99) | Phần còn lại sau khi trừ 75 ms |

SLO đặt trên p99 vì trung bình che mất đuôi chậm. `results/ramp.csv`, conc=32: mean 24,77 ms (tưởng như đạt) nhưng p99 75,23 ms.

**A2.** Exact search trên PaySim (`results/fraud.csv`, `index=none`): p50 11,58 ms, p99 17,95 ms (70 119 dòng, 1 client). Chưa cần ANN vì p99 dưới 25 ms. Nếu độ trễ tăng tuyến tính theo số dòng, p99 chạm 25 ms ở khoảng 70 119 × 25 / 17,95 ≈ 98 000 dòng; từ đó cần ANN hoặc chia nhỏ dữ liệu. Có tải đồng thời thì ngưỡng đến sớm hơn.

**A3.** (`results/ramp.csv`, `results/ramp.png`, pg-hnsw ef_search=40) Đầu gối ở conc=4: 1 434,3 QPS, p99 5,04 ms. Sau đó QPS không tăng mà độ trễ tăng; `server_cores` ≈ 1,97 cho thấy 2 lõi của Postgres đã bão hoà. `littles_L` khớp `conc` ở mọi mức (1,0; 2,0; 4,0; 8,0; 16,01; 32,03; 64,08). Cho 2 000 TPS: 2 000 / 1 434,3 = 1,39, cần 2 replica; thêm dự phòng N+1 là 3.

## Phần B: index và đánh đổi

**B1.** (`results/sweep.csv`, lượt đầu của mỗi engine, conc=8; `results/pareto.png`)

| engine | `--opt` | build (s) | dung lượng (MB) | RAM (MB) | `--set` rẻ nhất đạt recall ≥ 0,90 | recall | QPS |
|---|---|---:|---:|---:|---|---:|---:|
| pg-hnsw | mặc định | 80,1 | 371,1 (index) | 936,8 | ef_search=20 | 0,9058 | 2 084,4 |
| pg-vchordrq | mặc định | 21,2 | 394,4 (index) | 969,8 | probes=10 | 0,9009 | 1 231,1 |
| qd-int8 | mặc định | 20,1 | 755,0 (đĩa) | 385,8 | ef=32 | 0,9021 | 2 571,1 |

VectorChord build nhanh hơn HNSW khoảng 3,8 lần (21,2 s so với 80,1 s). Cái giá: ở recall ≈ 0,90 QPS chỉ bằng khoảng 59% (1 231 so với 2 084) vì phải quét nhiều cụm rồi tính lại khoảng cách. Dung lượng đĩa của Qdrant không so trực tiếp với kích thước index Postgres và thay đổi theo trạng thái segment. Không đo `halfvec`.

**B2.** qd-int8 ef=64 chạy 3 lần (`results/sweep.csv`): QPS 2 458,9; 2 485,6; 2 386,6 (biên độ khoảng 4%). Recall 0,9487; 0,9484; 0,9484. pg-vchordrq probes=10 chạy 2 lần lệch khoảng 6% (1 231,1 và 1 160,2). Vì vậy chỉ tin khác biệt QPS từ khoảng 10% trở lên, và khác biệt recall trên 0,01.

**B3.** (`results/fraud.csv`; HNSW chạy 3 lần, ghi khoảng min–max)

| index | tham số | recall@10 | fill | catch@1% | AUC | p99 (ms) |
|---|---|---:|---:|---:|---:|---:|
| exact | không | 1,0000 | 1,00 | 0,8915 | 0,9796 | 17,95 |
| HNSW m=16 | ef_search=5 | 0,480–0,485 | 0,50 | 0,868–0,888 | 0,962–0,966 | 0,50–0,55 |
| HNSW m=16 | ef_search=40 | 0,960–0,979 | 1,00 | 0,883–0,885 | 0,978–0,979 | 0,69–0,71 |
| HNSW m=4 | ef_search=5 | 0,379–0,436 | 0,50 | 0,832–0,846 | 0,943–0,964 | 0,46–0,58 |
| HNSW m=4 | ef_search=40 | 0,719–0,853 | 1,00 | 0,852–0,874 | 0,964–0,977 | 0,53–0,56 |
| IVFFlat lists=265 | probes=1 | 0,872–0,874 | ≈1,00 | 0,888–0,892 | 0,977–0,978 | 0,58–0,60 |
| IVFFlat lists=265 | probes=8 | 0,9999 | 1,00 | 0,8915 | 0,9796 | 2,00–2,02 |

- **B3a.** ef_search=5 cho fill 0,50: index chỉ giữ tối đa 5 ứng viên trong khi k=10. Không có exception. Phát hiện bằng metric "số dòng trả về / k" cho mỗi truy vấn và cảnh báo khi < 1.
- **B3b.** ef_search=5 (m=16) mất hơn nửa recall nhưng catch chỉ giảm 0,004–0,024 so với exact: 5 hàng xóm trả về vẫn chủ yếu là các điểm gần nhất, mà điểm số có trọng số 1/khoảng cách nên các điểm này quyết định. m=4 ở ef_search=40 có recall cao hơn nhiều nhưng catch vẫn giảm 0,018–0,040: đồ thị thưa bỏ lỡ cả vùng lân cận, nên một số hàng xóm quan trọng bị thay bằng điểm xa. Dao động giữa các lần build lớn (m=4 recall 0,719–0,853). Nên đặt SLO trên cả hai: catch@FPR là chỉ số nghiệp vụ, recall và fill để phát hiện index hỏng sớm.
- **B3c.** Exact đã nằm trong ngân sách (p99 17,95 ms), ANN giảm p99 xuống dưới 1 ms, tức mua thêm dư địa và thông lượng. Ở 100 triệu giao dịch (khoảng 1 400 lần), ngoại suy tuyến tính cho exact khoảng 25 giây mỗi truy vấn, nên bắt buộc dùng ANN.
- **B3d.** Gian lận PaySim đổi theo thời gian. Bộ nhớ không được cập nhật sẽ thiếu mẫu giống các ca mới, nên catch giảm dù recall vẫn cao. Đó là lý do có cam kết insert lag ≤ 2 s. Lab không đo trực tiếp mức giảm này.

## Phần C: lọc theo chi nhánh và RLS

(`results/branch.csv`, k=10, ef_search=40; `foreign_rows` = 0 ở mọi dòng)

| chi nhánh (tỉ lệ) | chế độ | fill | recall | p99 (ms) | `plan` |
|---|---|---:|---:|---:|---|
| 1 (9,8%) | post-filter / rls | 0,39 | 0,359 | 0,78 / 1,63 | HNSW |
| 1 | iterative strict / relaxed | 1,00 | 0,881 / 0,890 | 1,87 / 1,51 | HNSW |
| 1 | exact-btree | 1,00 | 1,000 | 13,30 | btree |
| 1 | qdrant | 1,00 | 1,000 | 1,66 | filtered HNSW |
| 18 (1,0%) | post-filter / rls | 0,05 | 0,045 | 0,91 / 1,82 | HNSW |
| 18 | iterative strict / relaxed | 1,00 | 0,881 / 0,930 | 25,88 / 6,39 | HNSW |
| 18 | exact-btree | 1,00 | 1,000 | 2,04 | btree |
| 18 | qdrant | 1,00 | 1,000 | 1,92 | payload-index (exact) |
| 95 (0,2%) | post-filter / rls | 1,00 | 1,000 | 0,77 / 2,07 | btree |
| 95 | qdrant | 1,00 | 1,000 | 1,76 | payload-index (exact) |

- **C1.** Fill kỳ vọng = min(1, 40 × tỉ lệ / 10): chi nhánh 9,8% là 0,39 (đo 0,392); chi nhánh 1% là 0,04 (đo 0,047). Chi nhánh 0,2% kỳ vọng 0,008 nhưng đo 1,00 vì planner chuyển sang btree. Giao dịch viên chi nhánh 1% thường thấy 0 hoặc 1 kết quả thay vì 10. Kiểm thử "0 dòng lạ" vẫn đạt khi trả về rỗng, nên phải kiểm cả fill và recall.
- **C2.** Chi nhánh nhỏ nhất: planner chọn btree bitmap + sort, tức tính chính xác trên toàn bộ dòng của chi nhánh, nên recall 1,0. Ở chi nhánh 10%, exact-btree tốn p50 7,93 ms, p99 13,30 ms. Luật đề xuất: chi nhánh đến khoảng 1% dùng exact-btree; chi nhánh lớn hơn dùng iterative relaxed nếu chấp nhận recall ≈ 0,89, ngược lại exact (vẫn dưới 25 ms ở 1 client).
- **C3.** Ở chi nhánh 1%, relaxed đạt recall 0,930 và p99 6,39 ms, strict đạt 0,881 và 25,88 ms (p99 trên 300 truy vấn còn dao động). Relaxed đổi thứ tự chính xác lấy tốc độ, nên phải sắp xếp lại ngoài CTE `MATERIALIZED`; nếu quên, thứ hạng hàng xóm trả về có thể sai.
- **C4.** (`results/leak-20261207-171004.json`, cả 8 phép thử đúng kỳ vọng)

| phép thử | dòng thấy | dòng chi nhánh khác | ý nghĩa |
|---|---:|---:|---|
| analyst + SET LOCAL | 1 864 | 0 | đường an toàn |
| analyst, quên đặt branch | 0 | 0 | fail-closed |
| pool: SET mức session | 17 605 | 17 605 | ngữ cảnh request trước còn lại |
| view security_invoker=false | 180 000 | 178 136 | bỏ qua RLS |
| view security_invoker=true | 1 864 | 0 | đã sửa |
| hàm SECURITY DEFINER | 10 | 8 | chạy quyền owner |
| hàm SECURITY INVOKER | 2 | 0 | không rò, nhưng thiếu dòng (2/10) |
| role BYPASSRLS | 180 000 | 178 136 | chỉ cho ETL, phải audit |

  Cách sửa và kiểm thử CI:
  - Pool: chỉ dùng `SET LOCAL` trong transaction. CI: đặt branch A, trả connection, mượn lại, `SELECT count(*)` phải bằng 0.
  - View: đặt `security_invoker=true`. CI: truy vấn `pg_class` tìm view trên `tx_branch` thiếu tuỳ chọn này, kết quả phải rỗng.
  - Hàm: dùng `SECURITY INVOKER`. CI: `pg_proc` không có hàm `prosecdef` đọc bảng giao dịch.
  - BYPASSRLS: CI so `SELECT rolname FROM pg_roles WHERE rolbypassrls OR rolsuper` với danh sách được phê duyệt.
- **C5.** Qdrant tính exact ở chi nhánh 1% (1 864 điểm) và 0,2% (358 điểm) vì dưới `full_scan_threshold` (~2 560), còn chi nhánh 10% (17 605 điểm) dùng filtered HNSW; giống luật ở C2. Qdrant không có RLS nên đề xuất chỉ cho gọi qua một gateway lấy `branch_id` từ JWT và tự chèn filter, khoá mạng trực tiếp tới Qdrant. Giá: thêm một chặng độ trễ, một thành phần phải vận hành và kiểm thử.

## Phần D: cuộc đua giờ cao điểm

Lượt tốt nhất (`results/leaderboard.csv`, `results/race-2A202603563-qd-int8-20261207-175416.json`): qd-int8, ef=64, **2 042,2 QPS**, p99 19,99 ms, recall 0,9495, 0 ghost, đạt SLO.

`insert_lag_p99_s`: 0,107 · `erasure_lag_p99_s`: 0,099 · `write_ratio`: 0,996

Lượt 1 cùng cấu hình trượt vì `write_ratio` 0,917.

1. Chọn Qdrant int8 vì ở recall ≥ 0,90 nó có QPS cao nhất Phần B (2 571 so với 2 084 của pg-hnsw) và dùng ít RAM (385,8 MB so với 936,8 MB).
2. Chọn ef=64 thay vì ef=32 vì recall 0,949 có dư địa so với 0,904, trong khi QPS gần như nhau (`results/sweep.csv`).
3. Loại pg-hnsw: Phần A cho thấy 2 lõi bão hoà quanh 1 434 QPS, và hai lượt churn 16 client chỉ ghi được 1 928 và 1 894 trên 3 000 dòng (`results/churn-pg-hnsw-*.json`).
4. Không chọn ef=128: lượt churn của nó chỉ ghi 2 720/3 000 (`results/churn-qd-int8-20261207-173935.json`).
5. Build lại ngay trước khi đua: các lượt chạy tiếp trên index đã qua churn bị khựng ghi vài giây. Tôi suy đoán do optimizer gộp segment, chưa chứng minh được.

## Phần E: memo kiến trúc cho hội đồng rủi ro

Lựa chọn: **kết hợp**. Postgres là nơi lưu gốc (RLS, backup, audit); Qdrant int8 là bản sao phục vụ tra vector.

1. **Số đo.** Qdrant ef=64: p99 19,99 ms và 2 042 QPS dưới tải đọc, ghi, xoá; recall 0,95. Fill ở chi nhánh 1% là 1,00. catch@1% chỉ đo trên exact và index pgvector (exact 0,8915), chưa đo trên Qdrant.
2. **Cô lập chi nhánh.** Postgres: RLS, `SET LOCAL`, role không BYPASSRLS. Qdrant: gateway bắt buộc filter. Đã thử 8 đường ở Postgres. Rủi ro còn lại: gateway lỗi hoặc bị gọi vòng, chưa kiểm thử.
3. **Dữ liệu nhạy cảm và xoá.** Lịch sử giao dịch là dữ liệu nhạy cảm (NĐ 356/2025, Điều 4 khoản 1 điểm k). Coi vector giao dịch cũng là dữ liệu cá nhân vì còn liên kết được với khách hàng. Quyền xoá: Luật 91/2025, Điều 4 và Điều 14; thời hạn theo NĐ 356 Điều 5 khoản 4 (thực hiện trong 20 ngày), `erasure_lag_p99_s` 0,099 s đáp ứng. Xoá mọi điểm theo `customer_id` ở cả hai nơi; Postgres cần VACUUM, Qdrant chờ optimizer dọn, và bản sao lưu phải có quy trình riêng. Hồ sơ phải giữ theo Luật 91 Điều 14 khoản 2 và Điều 19 thì cách ly trong Postgres, không để trong bộ nhớ tra cứu, và thông báo cho khách.
4. **Vận hành theo TT 09/2020.** Đề xuất cấp độ 3 (phục vụ khách hàng 24/7, Điều 5). Mã hoá hoặc bảo vệ khi lưu (Điều 8), sao lưu tự động và thử khôi phục (Điều 22), log tập trung (Điều 26), tài khoản dịch vụ có người chịu trách nhiệm (Điều 28). Thêm Qdrant nghĩa là thêm quy trình vận hành, phân quyền, sao lưu và hệ dự phòng cho nó. Cần xác minh các văn bản sửa đổi sau 2020.
5. **Rollback.** Tắt bước tra vector bằng cờ cấu hình, quay về rule engine; hoặc chuyển sang exact theo chi nhánh trên Postgres. Thời gian chuyển chưa đo.
6. **Giới hạn bằng chứng.** Dữ liệu mô phỏng; Cohere chỉ là proxy; máy 4 lõi, bộ sinh tải chạy chung; closed loop đánh giá đuôi thấp hơn thực tế; mới có 1 lượt race đạt trên 2 lượt.

## Ghi chú dùng AI

Công cụ: Claude (Anthropic). Dùng để gỡ lỗi cài đặt, gợi ý cấu hình đua và soạn văn bản báo cáo. Tôi tự chạy toàn bộ lệnh đo trên Codespaces; các số trong báo cáo lấy từ `results/`.
