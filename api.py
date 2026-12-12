"""Local demonstration API; the X-* headers only simulate auth, never use in production."""
from fastapi import FastAPI, Header, Path
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
import service

app = FastAPI(title='Fake DynamoDB CRUD')
table = service.FakeTable()
class Record(BaseModel):
    data: str

def respond(result):
    status, data = result
    if status == 204: return Response(status_code=204)
    return JSONResponse({'data': data} if status == 200 else {'status': status}, status_code=status)

@app.post('/users/{owner}/records/{item}')
def create(record: Record, owner: int = Path(gt=0), item: int = Path(gt=0), x_actor: int = Header(gt=0), x_authenticated: bool = Header(False)):
    return respond(service.create(table, x_actor, owner, item, record.data, x_authenticated))

@app.get('/users/{owner}/records/{item}')
def read(owner: int = Path(gt=0), item: int = Path(gt=0), x_actor: int = Header(gt=0), x_authenticated: bool = Header(False)):
    return respond(service.read(table, x_actor, owner, item, '', x_authenticated))

@app.delete('/users/{owner}/records/{item}')
def delete(owner: int = Path(gt=0), item: int = Path(gt=0), x_actor: int = Header(gt=0), x_authenticated: bool = Header(False)):
    return respond(service.delete(table, x_actor, owner, item, '', x_authenticated))
