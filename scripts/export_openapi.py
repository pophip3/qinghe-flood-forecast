"""Export the interface contract directly from the FastAPI application."""
import json
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app.main import app

from app.model_api import app as model_app
for name,service in [('openapi.json',app),('model-openapi.json',model_app)]:
    path=ROOT/'contracts'/name
    data=json.dumps(service.openapi(),ensure_ascii=False,indent=2,sort_keys=True)+'\n'
    if '--check' in sys.argv:
        assert path.read_text(encoding='utf-8')==data, name+' is stale'
        print(name+': PASS')
    else:
        path.write_text(data,encoding='utf-8')
