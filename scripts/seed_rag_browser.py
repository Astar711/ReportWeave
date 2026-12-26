"""仅为隔离的 Chrome 验收环境准备数据，依赖本机原始 V1 切片。"""
from pathlib import Path
import shutil,os,secrets,pymupdf
from hashlib import sha256
from reportweave.infrastructure.database.settings import DatabaseSettings
from reportweave.infrastructure.database.connection import Database
from reportweave.infrastructure.database.repositories.users import UserRepository
from reportweave.infrastructure.database.repositories.role_assignments import RoleAssignmentRepository
from reportweave.infrastructure.database.repositories.knowledge_bases import KnowledgeBaseRepository
from reportweave.infrastructure.database.repositories.knowledge_grants import KnowledgeGrantRepository
from reportweave.infrastructure.security.passwords import hash_password
from reportweave.domain.access import Role
from reportweave.interfaces.runtime import read_manifest
from reportweave.infrastructure.document_store import DocumentStore
from reportweave.rag.offline.ingest.identify import identify_report
from reportweave.rag.offline.chunking.chunk_builder import ChunkArtifact
from reportweave.rag.offline.indexing.resources import index_resources
from reportweave.rag.offline.indexing.postgres import build_postgres
from reportweave.application.rag.worker import connect
from reportweave.infrastructure.settings import load_settings,IndexSettings
db=Database(DatabaseSettings.load())
if db.engine.url.port != 55439 or db.engine.url.host != "127.0.0.1" or db.engine.url.database != "postgres":
    raise RuntimeError("requires disposable localhost fixture")
with connect(db) as c:
    if c.execute("SELECT count(*) FROM users").fetchone()[0]:
        raise RuntimeError("fixture database must be empty")
base=Path.cwd()
root=base/'artifacts/rag-real'
root.mkdir(parents=True,exist_ok=True)
shutil.copytree('configs',root/'configs',dirs_exist_ok=True)
shutil.copytree('evaluation_data_v2',root/'evaluation_data_v2',dirs_exist_ok=True)
for file in ('index','online'):
 p=root/f'configs/{file}.toml'
 p.write_text(p.read_text().replace('artifacts/models/',base.as_posix()+'/artifacts/models/'))
m=read_manifest(Path('artifacts/indexes'))
item=next(i for i in m.inputs if i.chunk_artifact_path.stem=='000333_2023')
artifact=ChunkArtifact.model_validate_json(item.chunk_artifact_path.read_bytes())
src=base/'data/reports/2023-2025/000333_2023.pdf'
os.chdir(root)
upload=base/'data/reports/2023-2025/600519_2025.pdf'
with pymupdf.open(upload) as pdf:
 assert len(pdf)==143 and '贵州茅台' in pdf[0].get_text()
shutil.copyfile(upload,'upload.pdf')
print(identify_report(Path('upload.pdf')))
store=DocumentStore(Path('artifacts/ingest/catalog.sqlite3'),Path('artifacts/ingest/objects'))
info=identify_report(src)
doc,_=store.register_version(info.identity,source_path=src,sha256=sha256(src.read_bytes()).hexdigest(),identification_evidence=info.identification_evidence)
chunks=[c.model_copy(update={'document_version_id':doc.version_id}) for c in artifact.chunks if any(s.pdf_page==161 for s in c.sources)]
artifact=artifact.model_copy(update={'document_version_id':doc.version_id,'chunks':tuple(chunks),'stats':artifact.stats.model_copy(update={'total_chunks':len(chunks)})})
path=Path('artifacts/chunks/sample.json')
path.parent.mkdir(parents=True,exist_ok=True)
path.write_text(artifact.model_dump_json())
with connect(db) as c:
 c.execute('create extension if not exists vector')
 c.execute('create extension if not exists pg_search')
 settings=load_settings(None,'index',IndexSettings,{})
 result=build_postgres([path],connection=c,**index_resources(settings,store))
 Path('artifacts/indexes/active.txt').write_text(result.manifest.index_version_id)
with db.sessions.begin() as s:
 pw=secrets.token_hex(16)
 Path('login.pass').write_text(pw)
 h=hash_password(pw)
 u=UserRepository(s)
 a=u.create('ragtester','工作台验证',h).id
 u.update_password_hash(a,h,must_change=False)
 for role in Role: RoleAssignmentRepository(s).set_role(a,role,True)
 repo=KnowledgeBaseRepository(s)
 for name in ['A基础年报','B上传库']:
  lib=repo.create(name,a).id
  KnowledgeGrantRepository(s).set_grant(a,lib,a,True)
  if name.startswith('A'): repo.ensure_document(lib,doc.version_id,a)
print('seeded')
