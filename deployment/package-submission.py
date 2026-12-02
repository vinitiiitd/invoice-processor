"""Export source without secrets, runtime state, dependencies or recordings."""
import hashlib
import os
from pathlib import Path
import zipfile

root=Path(__file__).resolve().parents[1]
out=root/'demo/invoice-processor-source.zip'
excluded={'.git','.secrets','backups','tmp','.venv','node_modules','.next',
          '__pycache__','.pytest_cache','test-results','output'}
files=[]
for directory, subdirs, names in os.walk(root):
    subdirs[:] = sorted(name for name in subdirs if name not in excluded)
    for name in sorted(names):
        path = Path(directory)/name
        if path.is_symlink() or not path.is_file() or name=='.DS_Store':
            continue
        if name.startswith('.env') and name!='.env.example':
            continue
        if name==out.name+'.sha256' or path.suffix in {'.pyc','.tsbuildinfo','.mp4','.aiff','.wav','.zip'}:
            continue
        files.append(path)
# Check credentials even when runtime secrets are separate from .env.
secret_names={'POSTGRES_PASSWORD','WORKFLOW_API_TOKEN','REVIEW_PASSWORD','N8N_ENCRYPTION_KEY',
              'ANTHROPIC_API_KEY','NVIDIA_API_KEY','DATABASE_URL'}
private=root/'.env'
values=set()
if private.exists():
    for line in private.read_text().splitlines():
        name,separator,value=line.partition('=')
        if separator and name.strip() in secret_names and len(value.strip())>=16:
            values.add(value.strip().encode())
for path in (root/'.secrets').glob('*'):
    if path.is_file():
        value=path.read_bytes().strip()
        if len(value)>=16:
            values.add(value)
for path in files:
    content=path.read_bytes()
    if any(value in content for value in values):
        raise SystemExit(f'Private credential value found in {path.relative_to(root)}; export stopped')
with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as archive:
    for path in files:
        archive.write(path,'invoice-processor/'+str(path.relative_to(root)))
digest=hashlib.sha256(out.read_bytes()).hexdigest()
(out.with_suffix('.zip.sha256')).write_text(digest+'  '+out.name+'\n')
print(f'Exported {len(files)} source files; {out.stat().st_size:,} bytes; SHA-256 {digest}')
