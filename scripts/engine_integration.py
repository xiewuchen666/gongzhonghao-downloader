"""Verify the bundled local engine without changing system proxy or trust."""
import tempfile
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from wechat_engine import WechatEngine
with tempfile.TemporaryDirectory(prefix='wechat-engine-check-') as directory:
 engine=WechatEngine(directory,Path(directory)/'output')
 try:
  engine.start(False)
  assert engine.call('/api/desktop/info')['app']=='mp-archive-desktop'
  assert engine.accounts()==[]
  assert engine.cert.exists()
  assert not (engine.data/'proxy-snapshot.json').exists()
  print('ISOLATED_ENGINE_START_OK')
 finally:engine.close()
 assert not engine.listening(2232) and not engine.listening(2233)
 print('OWNED_ENGINE_STOP_OK')
