from pathlib import Path
import hashlib,json,zipfile,ast
root=Path(__file__).resolve().parent
module=root/'steamawards_module';files=sorted(module.glob('*.py'))
for f in files:ast.parse(f.read_bytes())
archive=root/'module.zip'
with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
    for f in files:z.write(f,str(f.relative_to(root)))
manifest={'schema':1,'module':'steamawards_module','version':'1.0.0','sha256':hashlib.sha256(archive.read_bytes()).hexdigest()}
(root/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
print(manifest)
