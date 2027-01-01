from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter()


class EchoRequest(BaseModel):
    word: str


@router.post("/echo")
async def echo(data: EchoRequest):
    return {"text": f"You sent: {data.word}, and my reply: bye!"}
