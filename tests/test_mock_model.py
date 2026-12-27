from fastapi.testclient import TestClient
from scripts.mock_model import app,MOCK_ID,MOCK_VERSION
from app.service import engine_identity

def test_contract_mock_is_explicitly_not_actual_engine():
    c=TestClient(app)
    h=c.get('/health').json()
    assert h['engine_sha256']==MOCK_ID!=engine_identity()
    body={'rain':[1,2],'evaporation':[0,0],'params':{},'state':{},
          'expected_engine_sha256':MOCK_ID,'expected_engine_version':MOCK_VERSION}
    mock=c.post('/v1/simulate',json=body)
    assert mock.status_code==200 and mock.json()['output']['Q']==[0,0]
    body['expected_engine_sha256']=engine_identity()
    assert c.post('/v1/simulate',json=body).status_code==409
