from typing import List, Optional, Literal
from pydantic import BaseModel, Field
from fastapi import APIRouter, Depends

from app.core.rate_limit import rate_limit_dep
from app.dependencies import get_current_user_optional
from app.models.user import User
from app.services.chatbot_service import get_chatbot_response

router = APIRouter(prefix="/api/chatbot", tags=["Chatbot"])


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "model"]
    content: str = Field(..., min_length=1, max_length=2000)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=1000)
    history: Optional[List[ChatMessage]] = Field(default_factory=list, max_length=10)


class ChatResponse(BaseModel):
    reply: str
    suggestions: List[str] = []


@router.post("/ask", response_model=ChatResponse, dependencies=[Depends(rate_limit_dep("chatbot_ask", 20, 60))])
def ask_chatbot(
    payload: ChatRequest,
    current_user: Optional[User] = Depends(get_current_user_optional),
):
    history_dicts = [{"role": m.role, "content": m.content} for m in payload.history] if payload.history else []
    result = get_chatbot_response(current_user, payload.message, history_dicts)
    return ChatResponse(
        reply=result["reply"],
        suggestions=result.get("suggestions", []),
    )
