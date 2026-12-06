# Lab 21: Tra giao dịch tương tự trong luồng phê duyệt thẻ

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/python-3.11%E2%80%933.13-2e548a?style=flat-square">
  <img alt="Buổi" src="https://img.shields.io/badge/bu%E1%BB%95i-150%E2%80%B2-1a3355?style=flat-square">
  <img alt="Stack" src="https://img.shields.io/badge/stack-pgvector%20%C2%B7%20VectorChord%20%C2%B7%20Qdrant-2f8f5b?style=flat-square">
  <img alt="Track" src="https://img.shields.io/badge/AI20K-Track%202%20%C2%B7%20Day%2021-667085?style=flat-square">
</p>

Track infra · 150 phút · làm cá nhân · rubric 100 điểm ([RUBRIC](RUBRIC.md)).
Chủ đề ngày 21: vector DB, thuật toán index, phục vụ dưới tải. Bối cảnh là một ngân hàng bán lẻ, có thêm ràng buộc nghiệp vụ.

> **Dữ liệu mô phỏng.** PaySim là dữ liệu giao dịch mô phỏng (CC-BY-SA-4.0). Bộ sinh chi nhánh là dữ liệu tổng hợp. Cohere 100K là vector đoạn văn Wikipedia, chỉ dùng làm proxy độ khó. Không có dữ liệu khách hàng thật nào trong lab.

Các mốc và lệnh tự kiểm: [CHECKPOINTS](CHECKPOINTS.md). Quy định: [RULES](RULES.md). Nộp bài: [SUBMISSION](SUBMISSION.md).

## 0. Đề bài từ technical lead

Giảng viên đóng vai **technical lead nền tảng dữ liệu của một ngân hàng bán lẻ** và giao việc như sau:

> Ngân hàng muốn thêm bước "tìm các giao dịch đã biết gần giống giao dịch đang chờ duyệt" vào luồng phê duyệt thẻ. Điểm gian lận tính từ nhãn của các hàng xóm gần nhất.
>
> Ràng buộc:
> 1. Cả luồng phê duyệt trả lời trong khoảng 100 ms, nên bước tra vector chỉ được dùng **p99 ≤ 25 ms**.
> 2. Ca gian lận vừa xác nhận phải tra được sau **tối đa 2 s** (insert lag p99).
> 3. Khi khách yêu cầu xoá dữ liệu, **mọi** bản ghi của khách đó phải biến mất khỏi kết quả (0 ghost).
> 4. Nhân viên chi nhánh A **không được thấy** dữ liệu của chi nhánh B.
>
> Tuần sau các bạn bảo vệ kiến trúc trước hội đồng rủi ro. Tôi không nhận "HNSW nhanh nhất" hay số của vendor. Tôi cần số đo trên máy của chúng ta.

Bài đạt điểm cao là bài chỉ ra được bằng số đo:
- recall đổi lấy bao nhiêu QPS, và bao nhiêu **tỉ lệ bắt gian lận**;
- lọc theo chi nhánh làm hỏng recall ở đâu, và cách sửa nào không làm rò dữ liệu;
- hệ thống bão hoà ở mức đồng thời nào khi vừa đọc, vừa ghi, vừa xoá.

## 1. Mục tiêu học tập

Sau buổi lab, mỗi người làm được năm việc:

1. **Suy ngân sách độ trễ** từ SLO của cả luồng xuống SLO của một thành phần, rồi kiểm bằng định luật Little.
2. **Chọn điểm vận hành trên đường cong recall–QPS** cho HNSW, IVF+RaBitQ và các kiểu nén, và giải thích bằng cơ chế.
3. **Phân biệt recall với chỉ số nghiệp vụ.** Đo xem recall thấp, vừa, cao thay đổi tỉ lệ bắt gian lận bao nhiêu.
4. **Làm tìm kiếm có lọc theo chi nhánh cho đúng.** Hiểu vì sao RLS cộng HNSW cho ít kết quả hơn k, sửa bằng iterative scan hoặc payload index, và kiểm thử được 0 rò rỉ chéo, gồm cả các đường lách RLS.
5. **Vận hành dưới ghi đồng thời.** Đo độ tươi (insert lag), xoá theo khách hàng (0 ghost) và recall trên tập dữ liệu sống.

## 2. Kiến thức nền (đọc trước 20 phút)

Ký hiệu nguồn:
- [PR]: đã qua phản biện.
- [pre]: preprint chưa phản biện.
- [blog]: bài viết thực hành của người trong ngành, chưa kiểm chứng độc lập.

Mọi con số "tác giả báo" đều chưa được tái lập trong lab này. Với bài báo, người soạn mới đọc abstract. Đường dẫn ở [mục 12](#12-nguồn).

### 2.1 Vì sao ngân hàng tra vector khi phê duyệt thẻ

- **Chấm điểm bằng hàng xóm gần nhất.** Mã hoá giao dịch thành vector feature, tìm top-k giao dịch đã gắn nhãn gần nhất, rồi chấm điểm theo nhãn và khoảng cách của chúng. Đây là hướng của VecAug [pre] và TRE (AAAI) [PR].
  - TRE cảnh báo: gộp cả những hàng xóm ở xa làm điểm bị nhiễu.
  - Lab dùng điểm = trung bình nhãn gian lận, có trọng số 1/(khoảng cách + 0,001). Hàng xóm trùng hệt (khoảng cách 0) nặng gấp khoảng 1.000 lần hàng xóm ở khoảng cách 1.
- **Ngân sách độ trễ.** Một bài phân rã ngân sách chấm điểm gian lận thời gian thực [blog] đặt cả luồng trong khoảng 100 ms và tra feature trong 20–30 ms. Quá ngân sách thì giao dịch rơi sang giám sát bất đồng bộ, và gian lận lọt qua trước khi bị phát hiện.
- **Độ tươi.** Các bài thực hành [blog] nhấn mạnh: feature cũ không báo lỗi mà cho kết quả sai một cách tự tin. Vì vậy mỗi feature cần một cam kết độ tươi công bố rõ.
  - Snowflake tự công bố độ tươi P50 < 200 ms.
  - Lab đặt 2 s để vừa với máy lớp học.

### 2.2 Ba họ index

| Họ | Ý tưởng | Núm lúc search | Engine trong lab |
|---|---|---|---|
| Graph (HNSW) | Đồ thị nhiều tầng, tìm tham lam từ tầng thưa xuống tầng dày | `ef_search` / `ef` | `pg-hnsw`, `pg-halfvec`, `qd-*`, bảng `tx_*` |
| IVF + RaBitQ | Chia thành `lists` cụm, chỉ quét `probes` cụm gần nhất, ước lượng khoảng cách bằng mã RaBitQ rồi tính lại | `probes` | `pg-vchordrq`; IVFFlat ở Phần B3 |
| Nén vector | Search trên bản nén, rồi chấm lại top-k×oversampling bằng vector gốc | `rescore`, `oversampling` | `qd-int8`, `qd-turbo`, `qd-binary`, `pg-halfvec` |

Bối cảnh nghiên cứu:
- Graph index ở quy mô tỷ vector: SIGMOD 2025 [PR].
- RaBitQ (SIGMOD 2024, 2025) [PR] và TurboQuant (ICLR 2026) [PR]. Preprint "Revisiting RaBitQ and TurboQuant" [pre] báo không tái lập được một phần kết quả của TurboQuant.
- Bài CIDR 2026 [PR] chỉ ra rằng index pgvector nằm trong storage dạng page của Postgres nên chậm hơn một engine tách rời. Tác giả báo nhanh hơn 2,9–3,5× với HNSW.

**Đối chiếu với slide lý thuyết buổi 21.** Slide dùng thuật ngữ của FAISS. Trong lab, cùng khái niệm mang tên khác:

| Slide | Lab | Ghi chú |
|---|---|---|
| IVF `nlist`, `nprobe` | `lists`, `probes` (`pg-vchordrq`, IVFFlat ở B3) | Câu hỏi mở cuối slide ("nprobe bao nhiêu thì recall@10 đạt mà vẫn đúng SLA") chính là Phần B và D |
| HNSW `M`, `efConstruction`, `efSearch` | `m`, `ef_construction` / `ef_construct`, `ef_search` / `ef` | |
| PQ, rerank bằng vector đầy đủ | Không có PQ. Lab có nén vô hướng int8, binary, 4-bit (`qd-turbo`), RaBitQ, halfvec. "Rerank" của slide tương ứng `rescore` + `oversampling` | Cùng ý tưởng: tìm trên bản nén, chấm lại bằng vector gốc |
| DiskANN | Không có trong lab | Chỉ dùng để bàn ở memo: 100K vector nằm gọn trong RAM, quy mô thật thì khác |
| recall@k so với kNN chính xác | `recall` trong `sweep`, `fraud`, `branch`, `race` | B3 thêm chỉ số nghiệp vụ `catch@1%` bên cạnh recall, không thay recall |
| Ước lượng thô chi phí exact kNN (số phép nhân, RAM, băng thông) | Câu A2 và B3c | Dùng cùng cách nhân số dòng lên để suy ra quy mô cần ANN |
| Độ trôi tâm cụm IVF, phải train lại | Gợi ý cho B3d và lựa chọn engine ở Phần D | Luồng insert trong lab cùng phân phối với dữ liệu gốc, nên lab không đo được độ trôi này |

### 2.3 Tìm kiếm có lọc: chỗ hay sai nhất

Với HNSW, pgvector **lọc sau khi quét index**:
- index trả về tối đa `hnsw.ef_search` ứng viên (mặc định 40);
- điều kiện `WHERE branch_id = …` hoặc policy RLS loại bỏ các ứng viên của chi nhánh khác.

Truy vấn **không báo lỗi** khi còn lại ít hơn k dòng. Câu C1 yêu cầu bạn tự tính số dòng kỳ vọng và so với số đo.

Các cách sửa:

| Cách | Cơ chế | Cái giá |
|---|---|---|
| `SET hnsw.iterative_scan = strict_order` (pgvector ≥ 0.8.0) | Quét tiếp index cho đến khi đủ k dòng qua bộ lọc | Thêm CPU và độ trễ. Giới hạn bởi `hnsw.max_scan_tuples` |
| `relaxed_order` | Như trên, nhưng cho phép thứ tự lệch nhẹ. Phải sắp xếp lại bằng CTE `MATERIALIZED` | Nhanh hơn strict, phải viết SQL cẩn thận |
| Để planner chọn btree theo `branch_id` rồi tính khoảng cách chính xác | Chi nhánh nhỏ thì quét hết chi nhánh rẻ hơn dùng ANN | Chi nhánh lớn thì chậm |
| Qdrant: payload index trên `branch_id`, tạo **trước** khi nạp | Lọc ngay trong lúc duyệt đồ thị HNSW (filterable HNSW); nếu số điểm khớp filter dưới `full_scan_threshold` thì quét payload index, tức là exact | Thêm một hệ thống phải vận hành và đạt chuẩn an toàn |

Tài liệu: README pgvector, mục *Filtering* và *Iterative Index Scans*; tài liệu Qdrant về *payload index*.

### 2.4 RLS: cách cô lập chi nhánh, và các đường lách

Row-Level Security của Postgres gắn policy vào bảng:

```sql
ALTER TABLE tx_branch ENABLE ROW LEVEL SECURITY;
ALTER TABLE tx_branch FORCE ROW LEVEL SECURITY;        -- áp cả cho owner
CREATE POLICY branch_isolation ON tx_branch FOR SELECT
  USING (branch_id = nullif(current_setting('app.branch_id', true), '')::int);
```

- **Fail-closed.** Nếu quên đặt `app.branch_id` thì truy vấn trả về 0 dòng, không trả về toàn bộ bảng.
- **Bốn đường lách RLS mà lab kiểm thử**, theo bài walkthrough pgvector-RLS [blog] và Render [blog]:
  1. **Connection pool.** `SET app.branch_id` ở mức session còn bám trên connection. Request sau mượn lại connection đó và đọc dữ liệu của chi nhánh trước.
  2. **View thường.** View chạy bằng quyền của owner, nên bỏ qua RLS nếu owner là superuser hoặc có BYPASSRLS.
  3. **Hàm `SECURITY DEFINER`.** Hàm chạy bằng quyền owner, nên trả về top-k của toàn ngân hàng.
  4. **Role `BYPASSRLS`.** Cần cho ETL, nhưng role đó phải nằm trong danh sách audit.
- **Superuser luôn bỏ qua RLS, kể cả khi đã `FORCE`.** Ứng dụng phải chạy bằng role thường (`analyst`, NOBYPASSRLS).
- **RLS không sửa recall.** Policy RLS cũng chỉ là một bộ lọc sau index, nên gặp đúng vấn đề ở mục 2.3.

### 2.5 Pháp lý và vận hành (đầu vào cho memo Phần E)

- **Nghị định 13/2023/NĐ-CP đã hết hiệu lực.** Từ 01/01/2026 áp dụng **Luật Bảo vệ dữ liệu cá nhân 91/2025/QH15** (Điều 38) và **Nghị định 356/2025/NĐ-CP** (Điều 42 nghị định ghi NĐ 13 hết hiệu lực). Memo không được dẫn NĐ 13 như văn bản còn hiệu lực. Người soạn đã đọc nguyên văn hai văn bản này (bản ký số đăng trên Cổng TTĐT Chính phủ). Các điểm liên quan tới lab:
  - **Dữ liệu nhạy cảm.** NĐ 356, Điều 4 khoản 1 điểm k, xếp vào dữ liệu nhạy cảm: thông tin thẻ ngân hàng, lịch sử giao dịch tài khoản, thông tin tài chính và lịch sử giao dịch của khách hàng tại tổ chức tín dụng và trung gian thanh toán. Điều 4 khoản 2 yêu cầu quy định phân quyền hạn chế truy cập, quy trình xử lý và biện pháp bảo mật cho loại dữ liệu này. Bộ nhớ tra cứu của lab giữ đúng loại dữ liệu đó.
  - **Quyền xoá có điều kiện.** Luật 91, Điều 4 khoản 1 điểm d, cho chủ thể quyền yêu cầu xoá. Điều 14 khoản 1 liệt kê các trường hợp xoá, trong đó có khi chủ thể yêu cầu, khi hết thời hạn lưu trữ theo luật, và khi đã xong mục đích xử lý. Điều 14 khoản 2 loại trừ các trường hợp ở Điều 19, tức xử lý không cần đồng ý, trong đó có phòng, chống tội phạm và vi phạm pháp luật (Điều 19 khoản 1 điểm b) và "trường hợp khác theo quy định của pháp luật". Điều 14 khoản 5: không xoá được vì lý do chính đáng thì phải thông báo cho chủ thể. Điều 14 khoản 3: xoá phải bằng biện pháp an toàn, chặn khôi phục trái phép.
  - **Thời hạn xử lý yêu cầu xoá.** NĐ 356, Điều 5 khoản 4: phản hồi trong 02 ngày làm việc và thực hiện trong 20 ngày; 30 ngày nếu cần bên xử lý hoặc bên thứ ba thực hiện; gia hạn tối đa một lần, không quá 20 ngày, có nêu lý do.
  - **Ngân hàng.** Luật 91, Điều 27 khoản 1: thực hiện đầy đủ quy định về dữ liệu nhạy cảm và chuẩn an toàn của ngành; thông báo cho chủ thể khi lộ, mất thông tin tài khoản. NĐ 356, Điều 8: ghi log mọi hoạt động xử lý dữ liệu cá nhân, đánh giá tuân thủ hằng năm, thông báo lộ dữ liệu nhạy cảm trong 72 giờ cho cơ quan chuyên trách và chủ thể. Luật 91, Điều 23 khoản 1, cũng đặt mốc chậm nhất 72 giờ để báo cơ quan chuyên trách khi vi phạm có thể xâm phạm tính mạng, sức khoẻ, danh dự, nhân phẩm hay tài sản của chủ thể.
  - **AI và dữ liệu lớn.** Luật 91, Điều 30: xử lý dữ liệu cá nhân bằng AI phải phân loại theo mức rủi ro; hệ thống phải có xác thực, định danh và phân quyền truy cập. NĐ 356, Điều 9 bổ sung chính sách lưu và xoá, xác thực đa yếu tố và giám sát liên tục.
  - **Khử nhận dạng.** Luật 91, Điều 2 khoản 1: dữ liệu sau khi khử nhận dạng không còn là dữ liệu cá nhân. Điều 12 khoản 1: dữ liệu đã mã hoá vẫn là dữ liệu cá nhân. Một embedding tính từ giao dịch của một khách hàng có còn "xác định hoặc giúp xác định" khách hàng đó không là câu hỏi memo phải trả lời, không mặc định.
  - **Điều lab không kết luận.** Ngân hàng phải giữ hồ sơ giao dịch bao lâu do các luật chuyên ngành khác quy định, lab không đọc các luật đó. Lab chỉ mô phỏng phần kỹ thuật: sau khi lệnh xoá hoàn tất, không truy vấn nào còn trả về bản ghi đó. Việc bạn thiết kế xoá hay giữ lại, khử nhận dạng hay cách ly, phải viện dẫn được điều khoản.
- **Thông tư 09/2020/TT-NHNN** quy định về an toàn hệ thống thông tin trong hoạt động ngân hàng, ký ngày 21/10/2020. Theo Điều 56, thông tư có hiệu lực từ 01/01/2021 và thay Thông tư 18/2018. Người soạn đã đọc nguyên văn, nhưng **chưa kiểm tra các thông tư sửa đổi sau năm 2020**. Trước khi dẫn, bạn phải tự xác minh hiệu lực hiện hành. Các điểm liên quan tới lab:
  - **Phân loại thông tin (Điều 4).** "Thông tin cá nhân" gồm thông tin định danh khách hàng và thông tin về tài khoản, tiền gửi, tài sản gửi, **giao dịch** (khoản 3). "Thông tin bí mật" gồm bí mật nhà nước và thông tin hạn chế tiếp cận theo quy định của tổ chức (khoản 4). Điều 8 khoản 3 bắt buộc mã hoá, hoặc có biện pháp bảo vệ, khi tạo lập, trao đổi và lưu trữ thông tin bí mật. Điều 8 khoản 4 yêu cầu hệ thống từ cấp độ 3 có phương án chống thất thoát dữ liệu. Ngân hàng xếp vector giao dịch vào loại nào thì nghĩa vụ mã hoá khi lưu đi theo loại đó. Memo phải nói rõ bạn chọn loại nào và vì sao.
  - **Cấp độ hệ thống (Điều 5).** Cấp độ 3 gồm hệ thống phục vụ khách hàng phải chạy 24/7 và không chấp nhận ngừng ngoài kế hoạch (khoản 4 điểm c). Cấp độ 4 gồm hệ thống phục vụ khách hàng có dữ liệu từ 10 triệu khách trở lên (khoản 5 điểm b). Hệ thống gồm nhiều thành phần lấy cấp độ cao nhất của các thành phần (khoản 7). Bước tra cứu nằm trong luồng phê duyệt thẻ thuộc cấp nào thì bạn tự lập luận.
  - **Vận hành (Điều 20).** Từ cấp độ 3 phải có quy trình vận hành: bật tắt, sao lưu và khôi phục, xử lý sự cố, giám sát và ghi log; rà soát hằng năm (khoản 1). Môi trường production của hệ thống từ cấp độ 3, hoặc hệ thống xử lý dữ liệu cá nhân của khách hàng, phải tách khỏi môi trường phát triển và kiểm thử (khoản 3). Với hệ thống xử lý giao dịch khách hàng (khoản 4):
    - một người không được vừa khởi tạo vừa phê duyệt;
    - có biện pháp bảo đảm toàn vẹn;
    - mọi thao tác đều được ghi log.
  - **Sao lưu (Điều 22).** Từ cấp độ 3:
    - sao lưu tự động trong 24 giờ;
    - bản sao lưu đưa ra nơi khác chậm nhất ngày làm việc kế tiếp;
    - thử khôi phục ít nhất mỗi năm một lần.
  - **Log (Điều 26).** Từ cấp độ 2 phải ghi đăng nhập, thay đổi cấu hình, truy cập dữ liệu quan trọng và lỗi; từ cấp độ 3 ghi thêm hiệu năng. Thời gian lưu log:
    - cấp độ 2: 1 tháng trực tuyến, 6 tháng sao lưu;
    - từ cấp độ 3: 3 tháng trực tuyến, tập trung, và 1 năm sao lưu.

    Quản trị viên không được xoá hay sửa log hoạt động của chính mình (khoản 4). Các máy phải đồng bộ thời gian (khoản 5).
  - **Tài khoản và quyền (Điều 28, 30).** Mỗi người một tài khoản; tài khoản dùng chung phải được phê duyệt và gắn trách nhiệm cá nhân (Điều 28 khoản 1 điểm b). Tài khoản dịch vụ phải gán cho một người chịu trách nhiệm và chỉ dùng đúng mục đích (điểm c). Từ cấp độ 3, hoặc hệ thống có dữ liệu cá nhân khách hàng, tài khoản quản trị phải được kiểm soát, giám sát, giới hạn thời gian và truy cập qua máy trung gian (điểm d). Phân quyền tối thiểu, tới mức chức năng và quyền đọc, ghi, xoá, thực thi (Điều 30 khoản 3). Đối chiếu với các tài khoản `BYPASSRLS` và `SECURITY DEFINER` ở Phần C4.
  - **Đưa vào production và thay đổi (Điều 37, 41, 42).** Hệ thống mới hoặc nâng cấp từ cấp độ 2 phải có tài liệu thiết kế an toàn làm cùng yêu cầu nghiệp vụ, có kế hoạch kiểm thử, và báo cáo kiểm thử được duyệt trước khi lên production (Điều 37). Mỗi thay đổi phải được ghi nhận, lập kế hoạch, kiểm thử và phê duyệt, và **phải có phương án khôi phục nếu thay đổi thất bại** (Điều 41). Từ cấp độ 3, đổi phiên bản hệ quản trị cơ sở dữ liệu hay middleware phải kiểm thử ảnh hưởng. Từ cấp độ 3, hoặc hệ thống có dữ liệu cá nhân khách hàng, phải kiểm tra an toàn trước khi lên production và kiểm tra định kỳ (Điều 42).
  - **Dự phòng thảm hoạ (Điều 49–52).** Hệ thống dự phòng của hệ thống từ cấp độ 3 phải thay được hệ thống chính trong 4 giờ.
- **Câu hỏi kiến trúc cho memo.** pgvector nằm trong Postgres sẵn có, nên dùng lại được backup, audit và RLS. Qdrant là một hệ thống thứ hai, cũng phải đạt cấp độ an toàn và có cơ chế phân quyền riêng.

### 2.6 Phục vụ dưới tải

- **Closed loop:** `conc ≈ QPS × latency trung bình` (định luật Little).
  - Trước đầu gối: tăng client thì QPS tăng.
  - Sau đầu gối: chỉ có latency tăng.
- Closed loop đánh giá đuôi thấp hơn thực tế, vì khi server chậm thì client tự gửi chậm lại (coordinated omission).
- Ghi vào phần giới hạn của báo cáo: luồng giao dịch thẻ thật là open loop.

## 3. Dữ liệu: ba tầng, ba câu hỏi

Một tech lead không thử mọi thứ trên một bộ dữ liệu. Lab dùng ba bộ, mỗi bộ trả lời một câu hỏi khác:

| Tầng | Bộ dữ liệu | Câu hỏi | Dùng ở |
|---|---|---|---|
| **C: neo thực tế** | **PaySim**, tập con 100 000 hàng | Recall của index đổi thành tỉ lệ bắt gian lận bao nhiêu? | Phần A, B3 |
| **B: bộ sinh có hiệu chỉnh** | 200 000 giao dịch sinh bằng code, seed cố định, tham số lấy từ tập con PaySim | Lọc theo chi nhánh có giữ được recall không? Có rò dữ liệu không? | Phần C |
| **A: thử độ khó** | **Cohere 100K** (768 chiều) của VectorDBBench, metadata ngân hàng gán giả lập | Cấu hình index nào chịu được 16 client cộng ghi cộng xoá mà vẫn đạt SLO? | Phần B, D |

**PaySim** (Lopez-Rojas, Elmir, Axelsson 2016), xem [data/README.md](data/README.md):
- bản gốc có 6 362 620 giao dịch mô phỏng mobile money, 8 213 ca gian lận, giấy phép **CC-BY-SA-4.0**;
- gian lận chỉ xuất hiện ở hai loại TRANSFER và CASH_OUT;
- tỉ lệ gian lận trôi mạnh theo tuần;
- tập con phát cho học viên có 100 000 hàng: toàn bộ ca gian lận cộng giao dịch hợp lệ lấy mẫu, kèm trọng số để quy về tỉ lệ thật.

**Bộ sinh (tầng B):**
- 100 chi nhánh phân bố Zipf (chi nhánh lớn nhất ~19%, nhỏ nhất ~0,2%);
- có `customer_id` và feature velocity 24 giờ;
- `bank-prepare` in số kiểm độ trung thực so với PaySim (tỉ lệ gian lận, thống kê KS của log số tiền). Ghi các số này vào báo cáo.

**Cohere 100K:**
- **vector là đoạn văn Wikipedia, không phải giao dịch.** Chỉ dùng làm proxy độ khó cho ANN;
- khách hàng là một cách nhóm id cố định, trung bình ~2,9 dòng mỗi khách.

### 3.1 Feature: bẫy rò nhãn (đã gặp khi soạn lab)

Bản đầu có dùng các feature *sau giao dịch*: `newbalanceOrig`, `newbalanceDest` và các phần dư `err_*`. Kết quả là kNN chính xác đạt catch = 1,0 và AUC = 1,0. Nguyên nhân: các feature này tái tạo đúng luật sinh nhãn gian lận của PaySim.

Bộ phê duyệt thật không biết số dư *sau* khi giao dịch hoàn tất. Vì vậy lab chỉ giữ 10 feature *trước giao dịch*:
- loại giao dịch;
- log số tiền, log số dư trước của người gửi, log tỉ lệ số tiền / số dư;
- cờ "rút cạn tài khoản";
- log số dư trước của người nhận, cờ người nhận có số dư 0;
- giờ trong ngày (sin, cos);
- log velocity 24 giờ.

Sau khi sửa, catch và AUC đều dưới 1, và bài toán không còn tầm thường. Nếu bạn thấy catch = 1,0, hãy nghi ngờ trước khi ăn mừng.

## 4. Stack, ngân sách và chuẩn bị (làm trước buổi, CP0)

| Thành phần | Phiên bản | Ngân sách |
|---|---|---|
| PostgreSQL 18 + pgvector 0.8.2 + VectorChord 1.1.1 | `tensorchord/vchord-postgres:pg18-v1.1.1` | lõi 0–3 (cpuset), 3 GB RAM |
| Qdrant | `qdrant/qdrant:v1.20.3` (gRPC) | lõi 4–7 (cpuset), 3 GB RAM |
| Python 3.11–3.13 | psycopg 3, pgvector, qdrant-client, numpy, pandas, pyarrow, matplotlib (bản pin trong `requirements.txt`) | chạy trên host |

Cần Docker (Docker Desktop hoặc Docker Engine có Compose v2) và khoảng 6 GB RAM trống cho hai container.

**Bước 1: dữ liệu.** Có hai phần: tải về khoảng 510 MB, chiếm khoảng 820 MB trên đĩa sau khi giải nén. Tải ở nhà, trước buổi học.

*(a) Cohere 100K: tự tải* (~319 MB, nguồn công khai của VectorDBBench). Ở thư mục gốc repo, chạy:

```bash
python3 download_data.py        # Windows: py download_data.py
```

Script tải ba tệp vào `data/raw/` rồi kiểm SHA256. Tệp đã có và đúng checksum thì bỏ qua, nên chạy lại bao nhiêu lần cũng được. Script lỗi (mạng chặn, proxy) thì tải tay ba đường dẫn sau vào `data/raw/`, giữ nguyên tên tệp:

| Tệp | Dung lượng | Đường dẫn |
|---|---:|---|
| `shuffle_train.parquet` | 312,8 MB | https://assets.zilliz.com/benchmark/cohere_small_100k/shuffle_train.parquet |
| `test.parquet` | 3,1 MB | https://assets.zilliz.com/benchmark/cohere_small_100k/test.parquet |
| `neighbors.parquet` | 3,2 MB | https://assets.zilliz.com/benchmark/cohere_small_100k/neighbors.parquet |

```bash
mkdir -p data/raw && cd data/raw
curl -fLO https://assets.zilliz.com/benchmark/cohere_small_100k/shuffle_train.parquet
curl -fLO https://assets.zilliz.com/benchmark/cohere_small_100k/test.parquet
curl -fLO https://assets.zilliz.com/benchmark/cohere_small_100k/neighbors.parquet
cd ../..
```

Trên Windows PowerShell, thay `curl -fLO <url>` bằng `Invoke-WebRequest <url> -OutFile <tên tệp>`. Tải tay xong, `python3 check_setup.py` sẽ kiểm checksum.

*(b) PaySim: giảng viên phát file zip* `lab21-paysim.zip` (~190 MB, giải nén ra ~500 MB) qua LMS. Zip có sẵn thư mục `data/paysim/`, gồm:
- `paysim.csv`: bản PaySim đầy đủ (6,36 triệu giao dịch, bản mirror trên Hugging Face `kohdified/synthetic-financial-data`);
- `paysim-tx-100k.parquet` và `paysim-stats.json`: tập con 100 000 hàng và số thống kê tham chiếu, sinh từ `paysim.csv`;
- `SHA256SUMS`: checksum của ba tệp trên.

Giải nén ở thư mục gốc repo để các tệp nằm đúng `data/paysim/`:

```bash
unzip lab21-paysim.zip          # Windows: Expand-Archive lab21-paysim.zip -DestinationPath .
```

Có `paysim.csv` thì `bank-prepare` (bước 3) sinh lại tập con từ bản đầy đủ với seed cố định, nên bạn tự kiểm được cách lấy mẫu. Tập con sinh lại phải trùng checksum với bản trong zip.

Thư mục `data/` đã nằm trong `.gitignore` (trừ `SHA256SUMS` và `README.md`), nên dữ liệu không bị đẩy lên repo nộp bài.

**Bước 2: môi trường.**

```bash
docker compose up -d                       # d21lab-pg :55433, d21lab-qdrant :56334/:56335
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python3 check_setup.py                     # kiểm Python, gói, Docker, cổng, checksum dữ liệu
```

Trên Windows, chạy trong PowerShell: `py -m venv .venv`, `.venv\Scripts\Activate.ps1`, đặt `$env:PYTHONUTF8 = "1"` để in được tiếng Việt, rồi `py check_setup.py`.

**Máy dưới 8 lõi.** `compose.yaml` ghim lõi 0–7. Máy có 4–7 lõi thì bật thêm file ghi đè, ghim mỗi engine 2 lõi:

```bash
docker compose -f compose.yaml -f compose.small.yaml up -d
```

Số đo khi đó không so được với máy của người khác. Điều này không ảnh hưởng thứ hạng Phần D, vì giảng viên chạy lại cấu hình của mọi học viên trên cùng một máy (mục 8). Ghi rõ số lõi vào báo cáo.

**Bước 3: chuẩn bị dữ liệu.**

```bash
python lab.py prepare          # Cohere: agreement@10 phải bằng 1.0
python lab.py bank-prepare     # sinh data/bank/tx-branch.parquet và in số kiểm định độ trung thực
```

Khi `check_setup.py` in `Sẵn sàng` và hai lệnh trên chạy xong, máy đã sẵn sàng cho buổi lab.

Trước khi đo, tắt mọi container khác (CVAT, notebook, ...). Trên máy soạn lab, chỉ tắt một CVAT đang rảnh đã làm QPS của Qdrant tăng ~28%.

## 5. Phần A: ngân sách SLO (15 điểm, 20 phút)

```bash
python lab.py fraud --index none                          # PaySim: kNN chính xác, 1 client
python lab.py build --engine pg-hnsw && python lab.py ramp --engine pg-hnsw --set ef_search=40
```

- **A1.** Luồng phê duyệt có ngân sách 100 ms. Liệt kê các bước còn lại trong luồng (mạng, rule engine, model, ghi log, ...) và ước lượng thời gian cho từng bước. Từ đó lập luận vì sao bước tra vector nhận **p99 ≤ 25 ms**. Vì sao SLO đặt trên p99 chứ không phải trung bình?
- **A2.** Trên PaySim (bộ nhớ ~70 000 dòng × 10 chiều), kNN chính xác không dùng index có p50 và p99 bao nhiêu trên máy của bạn? Với quy mô này, có cần ANN không? Ở quy mô nào thì bắt buộc phải có? Ước lượng bằng cách nhân số dòng lên.
- **A3.** Từ `ramp` trên Cohere, tìm đầu gối, và kiểm cột `L=X*R` xấp xỉ `conc` (định luật Little). Nếu ngân hàng có 2 000 giao dịch thẻ/giây ở giờ cao điểm, cần bao nhiêu bản sao (replica) như máy của bạn để giữ p99 ≤ 25 ms?

## 6. Phần B: index và đánh đổi (20 điểm, 30 phút)

### B1–B2: đường cong recall–QPS trên Cohere (proxy độ khó)

Build và sweep **ít nhất 3 cấu hình**:
- `pg-hnsw` (đã build ở Phần A, chỉ cần sweep);
- ít nhất 1 cấu hình Postgres không phải HNSW float32;
- ít nhất 1 cấu hình Qdrant có nén.

```bash
python lab.py sweep --engine pg-hnsw                                   # index đã có từ Phần A
python lab.py build --engine pg-vchordrq && python lab.py sweep --engine pg-vchordrq
python lab.py build --engine qd-int8     && python lab.py sweep --engine qd-int8
python lab.py plot                       # results/pareto.png
```

Còn thời gian thì thêm `pg-halfvec` hoặc `qd-binary`. Không bắt buộc, nhưng có thêm điểm so sánh cho câu B1.

| Engine | Index | `--opt` | `--set` |
|---|---|---|---|
| `pg-hnsw` / `pg-halfvec` | HNSW float32 / float16 | `m=16,ef_construction=64` | `ef_search` |
| `pg-vchordrq` | IVF + RaBitQ | `lists=300,build_threads=4` | `probes`, `epsilon` |
| `qd-float` / `qd-int8` / `qd-turbo` / `qd-binary` | Qdrant HNSW, có hoặc không nén | `m=16,ef_construct=64`, cộng tuỳ chọn nén | `ef`, `rescore`, `oversampling` |

- **B1.** Lập bảng cho từng cấu hình: build, dung lượng, RAM, recall và QPS tại điểm recall ≥ 0,90 rẻ nhất. VectorChord build nhanh hơn HNSW bao nhiêu lần, và đổi lại mất gì? Nếu có đo `halfvec`: dung lượng giảm bao nhiêu, và vì sao QPS có thể tăng?
- **B2.** Chạy lại một điểm 3 lần. QPS và recall dao động bao nhiêu giữa các lần? Khác biệt bao nhiêu giữa hai cấu hình thì mới đáng tin?

### B3: recall có phải chỉ số nghiệp vụ không? (PaySim)

Bộ nhớ gồm các giao dịch PaySim tới bước giờ ở phân vị 70. Truy vấn là các giao dịch *sau* thời điểm đó: toàn bộ ca gian lận và 5 000 ca hợp lệ. Chia theo thời gian để không rò dữ liệu tương lai.

Lab báo các cột:
- `fill`: tỉ lệ số dòng trả về trên k;
- `recall`: so với kNN chính xác, tính theo khoảng cách;
- `catch@1%`: tỉ lệ bắt được gian lận khi chỉ cho phép 1% giao dịch hợp lệ bị gắn cờ;
- `prec`: precision, quy về tỉ lệ gian lận thật nhờ trọng số;
- `AUC`;
- p50/p99 ở 1 client.

```bash
python lab.py fraud --index hnsw --opt m=16,ef_construction=64
python lab.py fraud --index hnsw --opt m=4,ef_construction=16 --values 5,10,20,40
python lab.py fraud --index ivfflat --opt lists=265
```

- **B3a.** Tìm cấu hình có `fill` < 1. Vì sao index trả về ít hơn k dòng? Lỗi này có phát sinh exception không? Bạn sẽ phát hiện nó trong production bằng metric nào?
- **B3b.** So sánh mức giảm recall với mức giảm catch@1% giữa (i) HNSW m=16 với `ef_search` nhỏ nhất và (ii) HNSW m=4. Hai cách làm recall giảm có làm catch giảm như nhau không? Giải thích. Mỗi lệnh `fraud --index hnsw` build lại đồ thị, và HNSW chọn tầng của nút ngẫu nhiên. Hãy chạy mỗi cấu hình ít nhất 2–3 lần trước khi kết luận, và so chênh lệch giữa hai cấu hình với chênh lệch giữa các lần build. Gợi ý: xem gian lận PaySim phân bố trong không gian feature thế nào, và hàng xóm nào quyết định điểm.
  - Kết luận cho hội đồng: nên đặt SLO trên recall, trên catch@FPR, hay trên cả hai? Vì sao?
- **B3c.** Dùng p99 của exact search ở Phần A2. Nếu exact đã nằm trong ngân sách, ANN mua được gì? Thử lập luận ở quy mô 100 triệu giao dịch.
- **B3d (thảo luận).** Tỉ lệ gian lận PaySim tăng mạnh từ tuần đầu sang các tuần sau. Hồ sơ gian lận trong bộ nhớ "già" đi thì điều gì xảy ra với catch? Liên hệ với luật độ tươi ở Phần D.

## 7. Phần C: lọc theo chi nhánh và RLS (20 điểm, 30 phút)

```bash
python lab.py branch     # 180K giao dịch, 300 truy vấn, k=10, ef_search=40; chi nhánh ~10%, ~1%, ~0,2%
python lab.py leak       # 8 phép thử rò rỉ
```

Các chế độ trong `branch`:

| Chế độ | SQL / cơ chế |
|---|---|
| `post-filter` | `WHERE branch_id = $b ORDER BY emb <-> q LIMIT k`, chạy bằng superuser |
| `iterative-strict` / `iterative-relaxed` | Thêm `SET hnsw.iterative_scan = …`. Bản relaxed sắp xếp lại qua CTE `MATERIALIZED` |
| `exact-btree` | `ORDER BY (emb <-> q) + 0` để giấu index ANN, nên planner phải dùng btree `branch_id` |
| `rls` / `rls-iterative` | `SET LOCAL ROLE analyst` cộng `set_config('app.branch_id', b, true)`, không có `WHERE` |
| `qdrant` | Filter `branch_id` trên payload index |

Lập bảng 3 chi nhánh × các chế độ, mỗi ô có fill / recall / p99, và cột `foreign_rows`. p99 ở đây là p99 của 300 truy vấn với 1 client, nên dao động giữa các lần chạy. Chạy lại trước khi kết luận về khác biệt dưới ~2×.

- **C1.** So `fill` của `post-filter` và `rls` ở cả ba chi nhánh. Tính fill kỳ vọng từ `ef_search` × tỉ lệ chi nhánh rồi so với số đo.
  - Một giao dịch viên ở chi nhánh 1% sẽ thấy gì trên màn hình?
  - Vì sao một kiểm thử chỉ đếm "không có dòng của chi nhánh khác" có thể báo đạt dù hệ thống đang hỏng?
- **C2.** Ở chi nhánh nhỏ nhất, xem cột `plan`: planner chọn đường nào? Vì sao đường đó cho recall như bạn đo được? Ở chi nhánh 10% thì exact-btree tốn bao nhiêu? Đề xuất luật chọn đường đi theo kích thước chi nhánh.
- **C3.** So `iterative-strict` với `iterative-relaxed`. Cái gì đổi lấy cái gì? Vì sao bản relaxed bắt buộc phải sắp xếp lại bên ngoài, và điều gì xảy ra nếu quên?
- **C4.** Đọc kết quả `leak`. Với mỗi phép thử, ghi: số dòng thấy được, số dòng của chi nhánh khác, và ý nghĩa. Với mỗi trong **bốn đường lách** ở mục 2.4, nêu cách sửa và viết **một kiểm thử tự động** (mô tả bằng lời hoặc SQL) để CI bắt được trước khi lên production.
- **C5.** Đọc cột `plan` của các dòng `qdrant`. Ở chi nhánh nào Qdrant tính exact, ở chi nhánh nào chỉ xấp xỉ, và vì sao? Ngưỡng `full_scan_threshold` (xem `vlab/txstore.py`) giống luật chọn đường bạn đề xuất ở C2 ra sao?
  - Qdrant không có RLS: ai đảm bảo filter `branch_id` luôn có mặt trong mọi request? Đề xuất một cơ chế (API gateway, collection riêng cho mỗi chi nhánh, JWT có claim, ...) và nêu cái giá của nó.

## 8. Phần D: cuộc đua "giờ cao điểm" (30 điểm, 30 phút)

Đua trên Cohere 100K (proxy độ khó). Hằng số nằm trong `lab.py` (`RACE`).

| Điều kiện | Giá trị | Lý do nghiệp vụ |
|---|---|---|
| Client đồng thời | 16 (closed loop), 60 s | Giờ cao điểm |
| Ghi song song | +50 hồ sơ mới/s | Ca gian lận vừa xác nhận |
| Xoá song song | 4 khách/s, xoá **mọi** dòng của khách (~2,9 dòng/khách) | Yêu cầu xoá dữ liệu cá nhân |
| recall@10 trên tập sống, đo sau lượt đua | ≥ 0,90 | Chất lượng hàng xóm |
| p99 toàn lượt | ≤ 25 ms | Ngân sách luồng phê duyệt (Phần A) |
| `insert_lag_p99_s` | ≤ 2 s | Cam kết độ tươi |
| Ghost hit (trả về dòng đã xoá trước khi truy vấn bắt đầu) | 0 | Xoá phải có hiệu lực |
| Lỗi | 0 | |
| Ghi kịp | ≥ 95% số insert và số khách cần xoá | DB phải nuốt kịp luồng ghi |
| **Điểm** | **QPS nếu đạt tất cả, ngược lại 0** | |

Rò rỉ chéo chi nhánh không được đo trong lượt đua. Phần đó đã chấm ở Phần C.

```bash
python lab.py build --engine <engine> --opt <tuỳ chọn build>
python lab.py churn --engine <engine> --set <núm>     # tập dượt, không tính lượt
python lab.py race --team hv2101234 --engine <engine> --set <núm>
python lab.py leaderboard
```

Luật:
- Tối đa **3 lượt race** mỗi học viên. `churn` là tập dượt, không giới hạn. Mỗi lần gọi `race` được ghi vào `results/race-attempts.csv` trước khi chạy, kể cả lượt lỗi giữa chừng; labkit đếm theo tệp này.
- Không sửa `compose.yaml`, `compose.small.yaml`, `vlab/` hay `RACE`. Chỉ được chọn engine, `--opt` và `--set`.
- Mỗi lượt tự trả dữ liệu về tập gốc. Nếu lượt lỗi hoặc bị Ctrl+C trước khi trả về xong, index bị đánh dấu "bẩn" trong `results/state.json` và lệnh sau sẽ yêu cầu `build` lại. `churn --no-restore` cố ý để index bẩn.
- Dùng một mã học viên duy nhất cho `--team`, đặt theo MSSV (ví dụ `hv2101234`), trùng với `team` trong `submission/race-config.json`.

**Thứ hạng tính trên máy giảng viên.** Mỗi học viên đua trên máy khác nhau, nên QPS giữa các máy không so trực tiếp được. Bạn điền cấu hình chọn vào `submission/race-config.json`:

```json
{"team": "hv2101234", "engine": "qd-int8", "opt": "m=16,ef_construct=64", "set": "ef=64"}
```

- `opt` phải giống hệt chuỗi `--opt` đã dùng khi `build` (để trống `""` nếu dùng mặc định); `set` giống hệt `--set` của lượt race tốt nhất.
- Sau hạn nộp, giảng viên build và race lại cấu hình này trên cùng một máy cho mọi học viên. Kết quả đạt SLO và thứ hạng QPS lấy từ lượt chạy lại đó. Chi tiết chấm ở [RUBRIC](RUBRIC.md).
- QPS dao động giữa các lần chạy (câu B2). Đừng chọn cấu hình nằm sát ngưỡng SLO: một cấu hình đạt recall 0,901 trên máy của bạn có thể trượt trên máy khác.

Gợi ý, cần tự kiểm bằng số đo:
- Xem đầu gối của Phần A3. Ở 16 client, máy của bạn đang ở trước hay sau đầu gối? Núm search rẻ hơn ảnh hưởng thế nào tới p99 và hàng đợi?
- Một cấu hình có thể ghi đủ gần như mọi hàng mà vẫn trượt luật độ tươi. Luôn xem `insert_lag_p99_s` trong json, không chỉ `write_ratio`.

Bạn nộp kèm **5 câu giải thích**: vì sao chọn cấu hình này, dựa trên số đo nào ở Phần A–C.

## 9. Phần E: memo kiến trúc cho hội đồng rủi ro (15 điểm)

Tối đa 1 trang. Chọn một trong hai:
- **pgvector trong Postgres sẵn có**;
- **Qdrant tách riêng**, hoặc kết hợp.

Memo phải có:

1. **Số đo:** p99, QPS tại recall ≥ 0,90, catch@1% ở cấu hình chọn, fill ở chi nhánh 1%.
2. **Cô lập chi nhánh:** cơ chế nào, đã kiểm thử những đường rò nào (Phần C4), còn rủi ro nào.
3. **Dữ liệu nhạy cảm và quyền xoá:** dẫn đúng điều, khoản của Luật 91/2025/QH15 và Nghị định 356/2025 (mục 2.5). Xoá được thực hiện thế nào: theo `customer_id` qua bảng lineage. Đo được `erasure_lag_p99_s` bao nhiêu, so với thời hạn 20 ngày thì nút thắt nằm ở kỹ thuật hay ở quy trình? VACUUM và optimizer ảnh hưởng gì tới việc dữ liệu biến mất khỏi đĩa, và điều đó có đáp ứng yêu cầu xoá "bằng biện pháp an toàn" không? Khi nào ngân hàng được giữ lại hồ sơ dù khách yêu cầu xoá, và lúc đó vector của khách nằm ở đâu?
4. **Vận hành theo TT 09/2020:** hệ thống thuộc cấp độ mấy (Điều 5); vector xếp vào loại thông tin nào và từ đó có phải mã hoá khi lưu không (Điều 4, 8); sao lưu và khôi phục (Điều 22); log (Điều 26); tài khoản dịch vụ và quản trị (Điều 28). Thêm một hệ thống thì phải làm thêm những gì?
5. **Rollback:** nếu index mới làm catch giảm sau khi triển khai, quay lại bằng cách nào và mất bao lâu?
6. **Giới hạn của bằng chứng:**
   - PaySim là dữ liệu mô phỏng;
   - Cohere chỉ là proxy độ khó;
   - closed loop đánh giá thấp đuôi độ trễ;
   - 100K vector nằm gọn trong RAM, khác quy mô thật.

## 10. Bẫy thường gặp (đã gặp khi soạn lab)

1. **Rò nhãn qua feature sau giao dịch** (mục 3.1). Kết quả catch = 1,0 là dấu hiệu cần nghi ngờ, không phải để ăn mừng.
2. **Superuser bỏ qua RLS** kể cả khi đã `FORCE`. Đo RLS bằng role thường.
3. **`relaxed_order` trả về thứ tự lệch.** Phải sắp xếp lại ở truy vấn ngoài, qua CTE `MATERIALIZED`.
4. **Payload index của Qdrant phải tạo trước khi nạp.** Tạo sau thì các segment cũ chưa có index lọc.
5. **VectorChord cần `SET vchordrq.probes`** trước `EXPLAIN`. **Index halfvec** chỉ được dùng khi truy vấn viết đúng biểu thức `emb::halfvec(768)`.
6. **Qdrant index bất đồng bộ.** Chờ `status=green` trước khi đo.
7. **Load generator chạy chung máy.** Xem `srvCPU` trước khi kết luận engine nào nhanh hơn.
8. **Container khác chiếm CPU.** Một số container (ví dụ CVAT) có restart policy `always` và tự bật lại sau khi Docker khởi động lại. Kiểm `docker ps` trước khi đua.
9. **Chỉ một index ANN cho mỗi họ engine trên bảng Cohere.** `build` thay index cũ, và `results/state.json` ghi index hiện tại. Muốn `sweep` hoặc `race` một engine khác cùng họ thì `build` lại trước.

## 11. Sản phẩm nộp

Chi tiết ở [SUBMISSION](SUBMISSION.md). Tóm tắt:

1. `submission/REPORT.md` (3–5 trang): trả lời A1–A3, B1–B3, C1–C5, mỗi câu kèm số đo; bảng Phần B, bảng B3, bảng Phần C của bạn; dòng leaderboard và 5 câu giải thích; memo Phần E.
2. `submission/race-config.json`: cấu hình đua chọn để giảng viên chạy lại.
3. Thư mục `results/` (csv, json, `pareto.png`) do `lab.py` sinh, để người khác chạy lại được.

## 12. Nguồn

**Bối cảnh ngân hàng**
- Real-time fraud scoring in banking: latency budget and architecture [blog]: https://bi-art.com.tr/en/blog/real-time-fraud-scoring-in-banking-latency-budget-and-architecture
- Inside a real-time fraud detection system [blog]: https://www.samodongo.com/articles/inside-a-real-time-fraud-detection-system
- Snowflake, modern fraud detection platform (số tự công bố): https://www.snowflake.com/en/blog/modern-fraud-detection-platform-online-ml/
- VecAug [pre]: https://arxiv.org/html/2408.00513
- TRE, AAAI [PR]: https://ojs.aaai.org/index.php/AAAI/article/download/33359/35514

**Dữ liệu**
- PaySim: Lopez-Rojas, Elmir, Axelsson (2016), CC-BY-SA-4.0. Kaggle: https://www.kaggle.com/datasets/ealaxi/paysim1 · bản mirror HF dùng khi soạn lab: https://huggingface.co/datasets/kohdified/synthetic-financial-data
- IBM AMLworld, NeurIPS 2023 Datasets & Benchmarks [PR]: bài đọc thêm về mẫu đồ thị rửa tiền; lab không dùng: https://proceedings.neurips.cc/paper_files/paper/2023/file/5f38404edff6f3f642d6fa5892479c42-Paper-Datasets_and_Benchmarks.pdf
- Cohere 100K, VectorDBBench: https://github.com/zilliztech/VectorDBBench

**Pháp lý (đọc bản chính thức; số điều ở mục 2.5)**
- NĐ 13/2023 hết hiệu lực từ 01/01/2026: https://thuvienphapluat.vn/chinh-sach-phap-luat-moi/vn/ho-tro-phap-luat/chinh-sach-moi/102230/nghi-dinh-13-2023-nd-cp-ve-bao-ve-du-lieu-ca-nhan-het-hieu-luc-tu-01-01-2026
- Luật BVDLCN 91/2025/QH15 (thông qua 26/6/2025, hiệu lực 01/01/2026), NĐ 356/2025/NĐ-CP (hiệu lực 01/01/2026): Hệ thống văn bản Chính phủ, https://chinhphu.vn/?pageid=27160&docid=214590&classid=1&typegroupid=3 (người soạn đọc bản PDF ký số và bản DOCX của nghị định tải từ cổng này)
- Thông tư 09/2020/TT-NHNN: người soạn đọc nguyên văn bản .doc; chưa kiểm tra văn bản sửa đổi. Trang tra cứu: https://thuvienphapluat.vn/van-ban/Tien-te-Ngan-hang/Thong-tu-09-2020-TT-NHNN-an-toan-he-thong-thong-tin-trong-hoat-dong-ngan-hang-455885.aspx

**Lọc và RLS**
- pgvector, mục Filtering và Iterative Index Scans: https://github.com/pgvector/pgvector
- pgvector + RLS walkthrough [blog]: https://techtoknoow.blogspot.com/2026/10/blog-post.html
- Multi-tenant RAG với PostgreSQL/pgvector, Render [blog]: https://render.com/articles/multi-tenant-rag-postgresql-pgvector
- PostgreSQL, Row Security Policies: https://www.postgresql.org/docs/current/ddl-rowsecurity.html
- Qdrant, payload index và filtering: https://qdrant.tech/documentation/concepts/indexing/

**Index và phục vụ**
- Survey of Vector DBMS, VLDB Journal 2024 [PR]: https://arxiv.org/abs/2310.14021
- Graph-Based Vector Search: An Experimental Evaluation, SIGMOD 2025 [PR]: https://arxiv.org/pdf/2502.05575
- Big-ANN NeurIPS'23 [PR]: https://arxiv.org/abs/2409.17424
- Fast Vector Search in PostgreSQL: A Decoupled Approach, CIDR 2026 [PR]: https://www.vldb.org/cidrdb/papers/2026/p2-liu.pdf
- RaBitQ / Extended RaBitQ [PR]: https://github.com/VectorDB-NTU/Extended-RaBitQ · Revisiting RaBitQ and TurboQuant [pre]: https://arxiv.org/abs/2604.19528
- VectorChord: https://docs.vectorchord.ai · Qdrant quantization: https://qdrant.tech/documentation/guides/quantization/

Ghi chú về bằng chứng:
- Bài báo: người soạn mới đọc abstract.
- Pháp lý: đã đọc nguyên văn Luật 91/2025/QH15 (toàn văn) và Nghị định 356/2025/NĐ-CP (các Điều 4, 5, 8, 9, 42). Thông tư 09/2020/TT-NHNN đã đọc nguyên văn các Điều 4, 5, 8, 20–22, 26, 28, 30, 37–42, 49–52 và 56, nhưng chưa kiểm tra văn bản sửa đổi hay thay thế. Mục 2.5 là tóm tắt của người soạn, không phải tư vấn pháp lý; memo dẫn theo bản chính thức.
- Các số "tác giả báo" và số vendor chưa được tái lập trong lab này.
- README không chứa số tham chiếu. Số tham chiếu của người soạn đo trên máy soạn lab, ngày 06/12/2026, và chỉ dùng để chấm.
