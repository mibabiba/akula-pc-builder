import logging
from dataclasses import asdict

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_POST

from .intent import is_budget_reply, is_full_build
from .models import ChatMessage, ChatSession
from .services import ChatBuildResponse, GigaChatError, GigaChatService

logger = logging.getLogger(__name__)


def _serialize_build(response: ChatBuildResponse) -> dict:
    data = asdict(response)
    data["total_price"] = float(response.total_price)
    for comp in data["components"]:
        comp["price"] = float(comp["price"])
    return data


def chat_view(request):
    sessions = []
    if request.user.is_authenticated:
        sessions = ChatSession.objects.filter(user=request.user)[:50]
    return render(request, "assistant/chat.html", {"sessions": sessions})


@require_POST
@login_required
def send_message(request):
    message = (request.POST.get("message") or "").strip()
    session_id = request.POST.get("session_id") or "0"

    if not message or len(message) > 2000:
        return render(
            request,
            "assistant/_error_bubble.html",
            {"error": "Введите от 1 до 2000 символов."},
        )

    session = None
    is_new_session = False
    if (
        session_id.isascii()
        and session_id.isdigit()
        and 0 < int(session_id[:19]) < 2**63
        and len(session_id) <= 19
    ):
        session = ChatSession.objects.filter(pk=session_id, user=request.user).first()

    if session is None:
        title = message if len(message) <= 60 else message[:60] + "…"
        session = ChatSession.objects.create(user=request.user, title=title)
        is_new_session = True

    build_context = None
    if not is_new_session and is_budget_reply(message):
        previous = (
            session.messages.filter(role=ChatMessage.ROLE_USER)
            .order_by("-pk")
            .values_list("content", flat=True)[:10]
        )
        for previous_message in previous:
            if not is_budget_reply(previous_message):
                if is_full_build(previous_message):
                    build_context = previous_message
                break

    ChatMessage.objects.create(
        session=session, role=ChatMessage.ROLE_USER, content=message
    )

    error = None
    build_response = None
    try:
        build_response = GigaChatService().generate_build(
            message, build_context=build_context
        )
    except GigaChatError as e:
        error = str(e)
    except Exception:
        logger.exception("Assistant failed to answer")
        error = "Не удалось получить ответ. Попробуй отправить запрос ещё раз."

    if error:
        ChatMessage.objects.create(
            session=session, role=ChatMessage.ROLE_AI, content=error
        )
    else:
        serialized = _serialize_build(build_response)
        ChatMessage.objects.create(
            session=session,
            role=ChatMessage.ROLE_AI,
            content=build_response.reasoning,
            build_json=serialized,
        )

    session.save()  # обновляем updated_at

    return render(
        request,
        "assistant/_message_pair.html",
        {
            "user_message": message,
            "error": error,
            "build": build_response,
            "session": session,
            "is_new_session": is_new_session,
        },
    )


@login_required
def load_session(request, pk):
    session = get_object_or_404(ChatSession, pk=pk, user=request.user)
    messages = session.messages.all()
    return render(
        request,
        "assistant/_messages_thread.html",
        {"session": session, "chat_messages": messages},
    )


@require_POST
@login_required
def delete_session(request, pk):
    session = get_object_or_404(ChatSession, pk=pk, user=request.user)
    session.delete()
    response = HttpResponse(status=200)
    response["HX-Redirect"] = "/assistant/"
    return response
