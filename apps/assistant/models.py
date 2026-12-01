from django.conf import settings
from django.db import models


class ChatSession(models.Model):
    """Диалог пользователя с AI Ассистентом (аналог ChatSession из старого проекта)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_sessions"
    )
    title = models.CharField(max_length=200, default="Новый диалог")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        verbose_name = "Диалог с AI"
        verbose_name_plural = "Диалоги с AI"

    def __str__(self) -> str:
        return self.title


class ChatMessage(models.Model):
    """Одно сообщение в диалоге — от пользователя или от AI."""

    ROLE_USER = "user"
    ROLE_AI = "ai"
    ROLE_CHOICES = [(ROLE_USER, "Пользователь"), (ROLE_AI, "AI")]

    session = models.ForeignKey(ChatSession, on_delete=models.CASCADE, related_name="messages")
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    content = models.TextField(blank=True)
    # Если AI предложил сборку — сохраняем её структурированно, для повторного рендера.
    build_json = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        verbose_name = "Сообщение"
        verbose_name_plural = "Сообщения"

    def __str__(self) -> str:
        return f"{self.role}: {self.content[:40]}"
