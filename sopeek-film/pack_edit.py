"""用显式文件清单打包可重建的剪辑工程。"""
import json
from pathlib import Path
import re
from zipfile import ZIP_STORED, ZipFile

base = Path(__file__).resolve().parent
dest = base/'out/Sopeek-Fluent-Edit.zip'
files = set("""index.html film.js motion.js timeline.js package.json preview.js narration.js
brief.md 制作说明.md rebuild.ps1 bench.py silk.py pack_edit.py fonts/Mono.ttf audio/final.wav
assets/takes.json assets/land0.jpg assets/land1.jpg assets/land2.jpg
out/Sopeek-Fluent.png out/Sopeek-Fluent-Modes.png
qa/review_log.md qa/inspect-local.mjs qa/fluentText.log qa/fluentText.json qa/fluent-determinism.log
qa/acceptance-fluent.log qa/render-fluent.log qa/benchmark.json qa/export-check.txt
qa/fluent-sheet.png qa/fluent-phone.png qa/fluent-audio-wave.png qa/fluent-audio-spectrum.png
qa/format_scope.json qa/fluent-probe.json qa/position_check.py qa/fluent-position.json""".split())
files.update('qa/'+p.name for p in (base/'qa').glob('smoothFinal-strip-*.png'))
names = re.search(r"const names='([^']+)'", (base/'film.js').read_text(encoding='utf8'))
files.update(f'assets/{name}.png' for name in names.group(1).split())
takes = json.loads((base/'assets/takes.json').read_text(encoding='utf8'))
for tag in ['cover','fluid','aurora','mp4','mov','mkv','stretch','expand','two','three','four','close']:
    files.update('assets/live/'+r[2] for r in takes[tag])
assert len([f for f in files if f.startswith('assets/live/')])==1455
# 保留同一批实测目录的剩余实录帧，复现 1,488 项的样本量。
files.update('assets/live/'+p.name for p in (base/'assets/live').iterdir() if re.fullmatch(r'(?:fluid|aurora|cover|mp4|mov|mkv|expand|stretch|two|three|four|close)[0-9]{4}\.(?:png|jpg)', p.name))
assert len([f for f in files if f.startswith('assets/live/')])==1488
assert all((base/f).is_file() and (base/f).resolve().is_relative_to(base) for f in files)
with ZipFile(dest,'w',compression=ZIP_STORED) as archive:
    for f in sorted(files):
        archive.write(base/f,'sopeek-film/'+f)
with ZipFile(dest) as archive:
    assert archive.testzip() is None
    assert set(archive.namelist()) == {'sopeek-film/'+f for f in files}
    print(len(files),dest.stat().st_size)

