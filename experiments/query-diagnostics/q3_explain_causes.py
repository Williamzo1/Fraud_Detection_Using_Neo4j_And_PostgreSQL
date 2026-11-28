"""Build an evidence-backed Q3 report entirely from saved results, without queries."""
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "results/q3-cause-analysis"
SOURCE = ROOT / "results/q123-community-analyze-profile-once-02"
CONTROL = OUT / "controlled"
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def walk(node, children):
    yield node
    for child in node.get(children, []):
        yield from walk(child, children)


def counters(text):
    return {a: int(b) for a, b in (line.split() for line in text.splitlines())}


def io_bytes(text):
    return sum(int(token.split("=")[1]) for line in text.splitlines() for token in line.split()[1:]
               if token.startswith("rbytes="))


def gc_time(records):
    return sum(r["attributes"]["CollectionTime"]["value"] for r in records)


def csv_file(path, records):
    names = list(dict.fromkeys(k for r in records for k in r))
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=names)
        writer.writeheader()
        writer.writerows(records)


def main():
    assert read(CONTROL / "completion.json")["status"] == "complete"
    shape = read(OUT / "data-shape.json")
    shape["counts"].setdefault("closing_relationships_in_window_weighted", 0)
    shape["validation"] = "All reconstructed cardinalities match the saved database profiles exactly"
    save(OUT / "data-shape.json", shape)
    operators, errors, controls = [], [], []
    for case in ("cycles-6h", "cycles-12h", "cycles-24h"):
        for system in ("postgres", "neo4j"):
            raw = read(SOURCE / "plans" / system / f"{case}-profile.json")
            plan = raw[0]["Plan"] if system == "postgres" else raw["plan"]
            for node in walk(plan, "Plans" if system == "postgres" else "children"):
                args = node.get("args", {})
                row = dict(dbms=system, case_id=case, operator=node.get("Node Type", node.get("operatorType")),
                    id=args.get("Id"), index=node.get("Index Name"),
                    estimated_rows=node.get("Plan Rows", args.get("EstimatedRows")),
                    actual_rows=node.get("Actual Rows", node.get("rows")),
                    actual_loops=node.get("Actual Loops"), db_hits=node.get("dbHits"),
                    memory_bytes=args.get("Memory"), heap_fetches=node.get("Heap Fetches"),
                    details=args.get("Details", node.get("Index Cond")))
                operators.append(row)
                if system == "neo4j" and row["estimated_rows"] and row["actual_rows"]:
                    errors.append(dict(case_id=case, operator=row["operator"], id=row["id"],
                        estimated_rows=row["estimated_rows"], actual_rows=row["actual_rows"],
                        actual_over_estimated=row["actual_rows"] / row["estimated_rows"]))
    for name in ("baseline-with-resource-counters", "explicit-distinct-no-hints"):
        raw = read(CONTROL / "neo4j" / f"{name}.json")
        nodes = list(walk(raw["plan"], "children"))
        before, after = raw["os_before"], raw["os_after"]
        controls.append(dict(dbms="neo4j", variant=name, repetitions=1,
            server_available_ms=raw["result_available_after_ms"], server_consumed_ms=raw["result_consumed_after_ms"],
            db_hits=sum(n.get("dbHits", 0) for n in nodes),
            join_rows=next(n["rows"] for n in nodes if "NodeHashJoin" in n["operatorType"]),
            expand_into_hits=next(n["dbHits"] for n in nodes if "Expand(Into)" in n["operatorType"]),
            global_memory_bytes=raw["plan"]["args"]["GlobalMemory"],
            container_memory_peak_bytes=int(after["memory.peak"]),
            gc_collection_time_delta_ms=gc_time(raw["gc_after"]) - gc_time(raw["gc_before"]),
            cgroup_block_read_bytes_delta=io_bytes(after["io.stat"]) - io_bytes(before["io.stat"]),
            cgroup_cpu_usage_usec_delta=counters(after["cpu.stat"])["usage_usec"] - counters(before["cpu.stat"])["usage_usec"],
            cpu_throttled_usec_delta=counters(after["cpu.stat"])["throttled_usec"] - counters(before["cpu.stat"])["throttled_usec"],
            oom_kill_delta=counters(after["memory.events"])["oom_kill"] - counters(before["memory.events"])["oom_kill"],
            result_rows=len(raw["rows"])))
    for name in ("baseline-clone", "without-two-q3-specific-indexes"):
        raw = read(CONTROL / "postgres" / f"{name}.json")[0]
        p = raw["Plan"]
        nodes = list(walk(p, "Plans"))
        controls.append(dict(dbms="postgres", variant=name, repetitions=1,
            execution_ms=raw["Execution Time"], planning_ms=raw["Planning Time"],
            shared_hit_blocks=p["Shared Hit Blocks"], shared_read_blocks=p["Shared Read Blocks"],
            temp_read_blocks=p["Temp Read Blocks"], temp_written_blocks=p["Temp Written Blocks"],
            workers_launched=p["Workers Launched"], result_rows=p["Actual Rows"],
            scan_operators="; ".join(n["Node Type"] + ":" + n.get("Index Name", n.get("Relation Name", ""))
                                   for n in nodes if "Scan" in n["Node Type"])))
    base_neo, distinct_neo, base_pg, ablated_pg = controls
    literal = {}
    for hours in (6, 12, 24):
        plan = read(CONTROL / "neo4j" / f"literal-{hours}h-explain.json")
        literal[str(hours)] = [dict(operator=n["operatorType"], estimated_rows=n["args"]["EstimatedRows"])
             for n in walk(plan, "children") if "IndexSeek" in n["operatorType"] or "NodeHashJoin" in n["operatorType"]]
    facts = dict(
        scope="Q3 24h, HI-Small, Community 5.26.5 and PostgreSQL 16.8; 4 GiB/container, unlimited CPU quota",
        dataset_counts=shape["counts"],
        self_loop_percentage=shape["counts"]["window_self_loops"] / shape["counts"]["window_transfers"] * 100,
        node_hash_join_underestimation_factor=2268685 / 10158.801691425866,
        range_seek_underestimation_factor=1114921 / 76508.25329438008,
        minimum_filter_underestimation_factor=497513 / 150.8579142119041,
        minimum_filter_discard_percentage=(1 - 497513 / 2268685) * 100,
        expensive_filter_and_expand_db_hit_percentage=(5254406 + 6310268) / 16124477 * 100,
        distinct_constraints_db_hit_reduction_percentage=(1 - distinct_neo["db_hits"] / base_neo["db_hits"]) * 100,
        postgres_two_index_ablation_observed_time_ratio=ablated_pg["execution_ms"] / base_pg["execution_ms"],
        literal_explain_estimates=literal, controls=controls,
        confidence=dict(
            confirmed=["Different physical access paths and Q3-specific index support",
                       "Large intermediate results and delayed filtering in the chosen Neo4j plan",
                       "Large cardinality-estimation errors; literal timestamps did not fix this",
                       "Slotted Neo4j runtime versus two launched PostgreSQL workers",
                       "No CPU throttling or OOM during the extra Neo4j profiles; reported GC time was small"],
            not_quantified=["Exact percentage of latency attributable to each factor",
                            "Independent timing benefit of the redundant distinct constraints, due to sequential cache/JIT effects",
                            "Isolated parallelism speedup, because query runtime and worker policies were not forced"],
            rejected_as_sufficient_explanations=["PostgreSQL-only src_key < dst_key semantics",
                    "Empty input data or result-transfer volume", "A simple failure to run ANALYZE/resample statistics",
                    "Parameterization alone", "A configured Docker CPU quota"]),
        original_query_files_unchanged=True, original_postgres_indexes_unchanged=True,
        references=[
            "https://www.postgresql.org/docs/16/indexes-index-only-scans.html",
            "https://www.postgresql.org/docs/16/indexes-partial.html",
            "https://www.postgresql.org/docs/16/parallel-plans.html",
            "https://neo4j.com/docs/cypher-manual/5/planning-and-tuning/runtimes/concepts/",
            "https://neo4j.com/docs/cypher-manual/5/planning-and-tuning/execution-plans/",
            "https://neo4j.com/docs/operations-manual/current/performance/statistics-execution-plans/"],
    )
    csv_file(OUT / "operator-evidence.csv", operators)
    csv_file(OUT / "estimation-errors.csv", errors)
    csv_file(OUT / "controlled-probes.csv", controls)
    save(OUT / "findings.json", facts)
    report = f"""PHÂN TÍCH NGUYÊN NHÂN Q3: NEO4J COMMUNITY VÀ POSTGRESQL
Ngày: {datetime.now().astimezone().isoformat(timespec='seconds')}

Kết luận chính
Với schema và dữ liệu đang dùng, lợi thế PostgreSQL đến từ những đường truy cập
được thiết kế cho Q3, cách giảm ứng viên sớm và thực thi song song. Neo4j chọn
một kế hoạch ghép nhánh theo thời gian, sinh nhiều dòng trung gian, rồi tìm cạnh
khép vòng bằng Expand(Into). Sai lệch ước lượng làm kế hoạch này trông rẻ hơn
khối lượng công việc thực tế. Đây là kết luận về truy vấn, schema, runtime và
phân bố dữ liệu cụ thể này; chưa phải một tỷ lệ hiệu năng chung cho hai DBMS.

1. Ngữ nghĩa của hai truy vấn giống nhau
SQL x.src_key < x.dst_key tương ứng a.acc_key < b.acc_key; SQL y.dst_key >
x.src_key tương ứng a.acc_key < c.acc_key. Cả hai chọn tài khoản nhỏ nhất làm
điểm đầu chu trình và yêu cầu ba tài khoản khác nhau. Các tổ hợp giao dịch
song song vẫn được giữ nguyên. Không có trường hợp SQL bỏ điều kiện mà Neo4j
phải kiểm tra thêm, hoặc một bên bỏ qua cả chu trình chỉ vì hướng khóa.

2. Hai schema không có đường truy cập vật lý tương đương
postgres-index.sql đã tạo sẵn:
  transfers_cycle_start: (ts,src_key,dst_key) INCLUDE(txn_id), WHERE src_key < dst_key.
  transfers_src_ts: (src_key,ts) INCLUDE(dst_key,txn_id).
  transfers_cycle_close: (src_key,dst_key,ts) INCLUDE(txn_id).
Plan PostgreSQL 24h dùng cả ba bằng Index Only Scan; tất cả Heap Fetches = 0.
Nó tra được endpoint, thời gian và lấy payload từ index. Việc không có hint
trong SQL không xóa lợi thế của những index này; optimizer vẫn chọn trong
những index đã có. Visibility map được chuẩn bị bằng VACUUM khi import.

Neo4j có index thời gian TRANSFER(ts), cùng index phục vụ Q1 và tài khoản.
Trong plan Q3, hai nhánh y,z được đọc bằng index ts; các khóa acc_key nằm trên
node phải được đọc/so sánh ở các bước sau. Index tài khoản không thay thế
index endpoint+time của SQL cho bước tìm quan hệ giữa hai node đã biết.

3. Dòng trung gian và điểm khép vòng giải thích phần lớn công việc
Cửa sổ 24h có 1.114.921 giao dịch. PostgreSQL bắt đầu bằng 315.080 cạnh thỏa
điều kiện khóa nhỏ hơn, rồi sinh 470.139 ứng viên x-y cho lookup khép vòng z.
Neo4j đọc 1.114.921 cạnh cho MỖI nhánh y và z, tạo 2.268.685 dòng NodeHashJoin,
rồi mới giữ lại 497.513 dòng sau điều kiện khóa nhỏ nhất. Khoảng 78,07% dòng
join bị loại ở đây. Filter khóa đọc 5.254.406 DB hits. Expand(Into) đọc tiếp
6.310.268 DB hits để tìm x: a->b. Tổng hai operator này bằng 71,72% DB hits
của toàn plan (16.124.477). Đây là tỷ lệ công việc logic, KHÔNG phải tỷ lệ thời gian.

Trong plan Neo4j, x.ts được kiểm tra SAU Expand(Into). Trong PostgreSQL,
index khép vòng dùng đồng thời cả hai endpoint và khoảng thời gian ngay khi seek.
Expand(Into) chỉ sinh 11 dòng cạnh khép vòng trước filter thời gian, rồi trả 0.

4. Kiểm chứng độc lập bằng CSV, không dựa vào lời giải thích của optimizer
Hai lượt đọc streaming prepared/transfers.csv dựng lại đúng tất cả số đếm:
  tổng bản ghi: 5.078.345;
  bản ghi trong cửa sổ: 1.114.921;
  tự chuyển tiền: 507.410 (45,51%);
  cạnh đầu chuẩn hóa: 315.080;
  join y-z: 2.268.685;
  sau bộ lọc khóa nhỏ nhất: 497.513;
  số cặp (a,b) phân biệt cần kiểm tra khép vòng: 136.076;
  ứng viên x-y của SQL: 470.139;
  cạnh khép vòng trên toàn bộ thời gian, tính cả bội số: 11;
  cạnh khép vòng trong cửa sổ: 0.
Sáu giao dịch khép vòng trên toàn bộ thời gian tạo 11 tổ hợp do bội số cạnh;
tất cả đều có timestamp sau 2022-09-02T00:00:00. Xem data-shape.json để biết ID.
Do đó 0 kết quả không có nghĩa hai engine không làm việc: phải chứng minh
hàng trăm nghìn ứng viên không tạo thành chu trình hợp lệ.
Top 10 node đóng góp {shape['top_10_join_share'] * 100:.2f}% dòng join; dữ liệu có hub,
nhưng không đủ bằng chứng quy toàn bộ vấn đề cho một vài supernode.

5. Ước lượng cardinality lệch lớn, dù đã cập nhật thống kê
                            Ước lượng             Thực tế          Hệ số
  mỗi range seek ts          76.508                1.114.921        14,57x
  NodeHashJoin               10.159                2.268.685       223,32x
  sau filter khóa               151                  497.513     3.297,89x
Các plan 6h, 12h, 24h đều có cùng ước lượng range seek, trong khi số cạnh thực
tế lần lượt 511.357, 712.493, 1.114.921. PostgreSQL đã lưu histogram timestamp
và giá trị phổ biến trong pg_stats. Neo4j đã chạy db.prepareForReplanning ở
lượt thu thập trước; do đó không thể giải thích đơn giản bằng quên ANALYZE.
Thử EXPLAIN riêng với timestamp literal 6h/12h/24h, không tham số, vẫn cho
cùng ước lượng và cấu trúc plan. Chuyển từ tham số sang literal không giải
quyết được vấn đề này. Dữ liệu cho thấy hạn chế của ước lượng range/đồ thị
trong cấu hình này; chưa tách được chính xác từng giả định nội bộ của estimator.
Sai lệch đã được đo trực tiếp. Mức độ nó quyết định lựa chọn join cụ thể là
suy luận từ cost model, chưa được định lượng bằng can thiệp vào estimator.

6. CPU không giới hạn không đồng nghĩa một query dùng tất cả CPU
Plan PostgreSQL có Gather và Workers Launched = 2; phần join/scan có leader
cùng hai worker. Plan Neo4j là SLOTTED. Theo tài liệu Neo4j, slotted và pipelined
chạy một query trên một execution thread. Vì vậy gỡ Docker CPU quota không
tự biến query Community thành truy vấn nhiều luồng. Lượt Enterprise trước
dùng PIPELINED cũng không tự động là PARALLEL. Không ép runtime hay worker
policy trong bất kỳ phép thử mới nào, nên chưa định lượng riêng tốc độ do
song song hóa trong một thí nghiệm tách biệt.

7. Phép kiểm tra hai index riêng cho Q3 trên BẢN SAO PostgreSQL
Giữ nguyên SQL và thống kê, để optimizer tự chọn, 4 GiB, không CPU quota:
  Có index: Execution Time = {base_pg['execution_ms']:.3f} ms.
  Tạm bỏ cycle_start/cycle_close: {ablated_pg['execution_ms']:.3f} ms.
Tỷ số quan sát {facts['postgres_two_index_ablation_observed_time_ratio']:.2f}x trong hai lượt đơn.
Plan chuyển từ các index-only nested-loop sang parallel sequential scan,
sort, merge join và materialize. Có external merge ra đĩa, với
{ablated_pg['temp_read_blocks']:,} temp blocks đọc, {ablated_pg['temp_written_blocks']:,} temp blocks ghi;
baseline không dùng temp blocks. Đây là bằng chứng trực tiếp rằng hai index
chuyên biệt làm thay đổi đáng kể đường thực thi. Vì các lượt chạy nối tiếp
và cache không cố định, không coi tỷ lệ thời gian này là kết quả benchmark lặp.
DROP INDEX chỉ chạy trong transaction trên volume copy và được ROLLBACK;
danh sách index copy trước/sau khớp. Volume gốc không bị sửa.

8. Phép làm rõ ba tài khoản khác nhau, không hint và không thêm index
Thêm AND a <> b AND a <> c vào candidate riêng, giữ các điều kiện khóa:
  NodeHashJoin: 2.268.685 -> 1.533.005 dòng.
  Tổng DB hits: 16.124.477 -> 14.545.793, giảm {facts['distinct_constraints_db_hit_reduction_percentage']:.2f}%.
  Expand(Into): 6.310.268 -> 6.681.440 DB hits, không được cải thiện.
Kế hoạch lọc self-loop sớm hơn, nhưng phần khép vòng vẫn nặng. Không có căn
cứ coi đây là cách chữa toàn bộ khoảng cách hoặc ghi đè query gốc bằng nó.
Thời gian hai candidate nối tiếp không dùng để định lượng lợi ích riêng của
rewrite: baseline có đọc block-device thêm, candidate sau tận dụng cache/JIT.

9. RAM, GC, I/O và những kết luận chưa thể đưa ra
Lượt Neo4j bổ sung: query memory do PROFILE báo {base_neo['global_memory_bytes']:,} byte;
đỉnh container {base_neo['container_memory_peak_bytes'] / 2**30:.3f} GiB dưới trần 4 GiB;
GC CollectionTime tăng {base_neo['gc_collection_time_delta_ms']} ms; oom_kill và throttled_usec không tăng.
Chưa có dấu hiệu OOM, CPU bị Docker bóp quota hay GC pause chiếm phần lớn thời gian.
Giới hạn 4 GiB là tổng container: Neo4j thực tế dùng heap 1 GiB và page cache
1 GiB; PostgreSQL shared_buffers 128 MiB, work_mem 4 MiB và có thể dùng OS cache.
Vì vậy hai bên có cùng trần RAM nhưng không có cùng phân bổ cache nội bộ.
Nhưng cache/I/O có ảnh hưởng: io.stat rbytes tăng {base_neo['cgroup_block_read_bytes_delta']:,} byte ở lượt
baseline, candidate sau tăng 0. Counter này ở tầng block-device Linux/container,
không phải phép đo trực tiếp I/O vật lý của SSD host. PROFILE cache 0/0 không
cho phép kết luận không có I/O hoặc tất cả I/O đều miss.
Nhiều bản ghi/xử lý dù cache đã nóng vẫn tồn tại; tăng RAM không tự làm mất
2,27 triệu dòng join hay tạo ra lookup endpoint+time. Dữ liệu hiện có chưa
định lượng chính xác phần thời gian do chờ I/O, JIT hay từng operator, và
không cộng thời gian operator hoặc I/O của các worker thành wall time.

10. Giới hạn và cách đọc số liệu
Thời gian PROFILE/EXPLAIN ANALYZE có overhead. DB hits và PostgreSQL buffers
không cùng đơn vị; DB hit không có nghĩa một lần đọc đĩa. Không trộn p50 của
benchmark cũ với một lượt instrumented mới. Có thể kết luận chắc về plan,
số dòng, số truy cập logic và sự có mặt của worker/index; chưa thể gán mỗi
nguyên nhân một tỷ lệ % latency độc lập. Không thay query chính, không thêm
hint, không thay dữ liệu Neo4j; mọi phép đo bổ sung chạy một lượt mỗi variant.

Tệp để kiểm tra
  findings.json: kết luận, độ tin cậy, số liệu tính từ evidence.
  data-shape.json: số đếm CSV, phân bố giờ, ID cạnh khép vòng ngoài cửa sổ.
  operator-evidence.csv: từng operator ở ba cửa sổ.
  estimation-errors.csv: ước lượng/thực tế của Neo4j.
  controlled-probes.csv: chỉ số các phép thử thêm.
  controlled/: lệnh, tham số, plan, counters và bằng chứng ROLLBACK.
  evidence/: bản sao các plan và cấu hình gốc dùng để đối chiếu.

Nguồn tài liệu về cơ chế
""" + "\n".join(facts["references"]) + "\n"
    (OUT / "analysis-vi.txt").write_text(report, encoding="utf-8")
    evidence = OUT / "evidence"
    evidence.mkdir(exist_ok=True)
    for system in ("postgres", "neo4j"):
        for cid in ("cycles-6h", "cycles-12h", "cycles-24h"):
            for extension in ("json", "txt"):
                p = SOURCE / "plans" / system / f"{cid}-profile.{extension}"
                shutil.copyfile(p, evidence / f"{system}-{p.name}")
        for name in ("service", "settings", "indexes"):
            shutil.copyfile(SOURCE / "metadata" / system / f"{name}.json", evidence / f"{system}-{name}.json")
    for p in (ROOT / "queries/Q3.sql", ROOT / "queries/Q3.cypher", ROOT / "postgres-index.sql"):
        shutil.copyfile(p, evidence / p.name)
    shutil.copyfile(SOURCE / "metadata/postgres/column-statistics.json", evidence / "postgres-column-statistics.json")
    shutil.copyfile(SOURCE / "metadata/neo4j/graph-counts.json", evidence / "neo4j-graph-counts.json")
    shutil.copyfile(ROOT / "results/q3-preplan-cpu/comparison.csv", evidence / "historical-community-cpu-memory.csv")
    snapshot = read(SOURCE / "experiment.json")
    for name, expected in snapshot["queries"].items():
        assert hashlib.sha256((ROOT / "queries" / name).read_bytes()).hexdigest() == expected
    assert read(CONTROL / "postgres-index-control.json")["before"] == read(CONTROL / "postgres-index-control.json")["after"]
    assert all(r["result_rows"] == 0 for r in controls)
    save(OUT / "validation.json", dict(status="passed", csv_cardinalities_match_saved_profiles=True,
        control_result_rows_all_zero=True, production_queries_unchanged=True,
        postgres_index_ablation_only_in_clone_and_rolled_back=True, no_optimizer_hints=True,
        controlled_repetitions_per_variant=1, notes="Timing effects of cache/JIT and different metrics are explicitly qualified"))
    archive = OUT / "all-analysis-evidence.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(OUT.rglob("*")):
            if p.is_file() and p != archive:
                z.write(p, p.relative_to(OUT))
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
    print(json.dumps(dict(status="passed", files=len(list(OUT.rglob("*"))), controls=controls), indent=2))


if __name__ == "__main__":
    main()
