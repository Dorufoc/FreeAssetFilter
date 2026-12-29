"""测量本机原生目录扫描开销，固定素材，逐次核对结果。"""
import json
import os
from pathlib import Path
from statistics import median
import sys
from time import perf_counter_ns

base = Path(__file__).resolve().parent
os.environ['SPK_DATA_DIR'] = str(base / 'qa/bench-runtime')
sys.path.insert(0, str(base.parent/'src'))

from sopeek.core.native import api
from sopeek.services.previewer_registry import PreviewerRegistry


def benchmark() -> None:
    """记录预热后 101 次扫描的耗时（含 Python 桥接），不包含缩略图与绘制。"""
    folder = base/'assets/live'
    expected = {f.name for f in folder.iterdir()}
    assert api.supports('scan') and len(expected) > 1000
    timings = []
    for iteration in range(104):
        start = perf_counter_ns()
        rows = api.scan_directory(str(folder))
        ms = (perf_counter_ns()-start)/1e6
        assert rows and len(rows)==len(expected) and {e['name'] for e in rows}==expected
        if iteration >= 3:
            timings.append(ms)
    summary = dict(n=len(expected), median_ms=median(timings), passes=len(timings),
                   registered=len(PreviewerRegistry._EXTENSION_MAP))
    print(summary)
    (base/'qa/benchmark.json').write_text(json.dumps(dict(**summary,ms=timings),indent=2), encoding='utf8')


if __name__=='__main__':
    benchmark()

