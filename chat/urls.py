from django.urls import path

from . import views
from . import api_views

app_name = "chat"
urlpatterns = [
    path("api/conversations/", api_views.conversation_list, name="api_conversations"),
    path("api/conversations/start/", api_views.start_conversation, name="api_start_conversation"),
    path("api/conversations/<uuid:conversation_id>/messages/", api_views.messages, name="api_messages"),
    path("api/conversations/<uuid:conversation_id>/read/", api_views.mark_read, name="api_mark_read"),
    path("api/notifications/", api_views.notifications, name="api_notifications"),
    path("api/messages/<uuid:pk>/<str:action>/", api_views.message_action, name="api_message_action"),
    path("api/attachments/<uuid:pk>/", api_views.attachment, name="api_attachment"),
    path("", views.inbox, name="inbox"),
    path("inbox-data/", views.inbox_api, name="inbox_data"),
    path("notifications/", views.notifications, name="notifications"),
    path("with/<int:user_id>/read/", views.mark_read, name="mark_read"),
    path("attachments/<uuid:pk>/", views.attachment, name="attachment"),
    path("with/<int:user_id>/", views.with_user, name="with_user"),
    path("with/<int:user_id>/messages/", views.messages_api, name="messages"),
    path("messages/<uuid:pk>/<str:action>/", views.message_action, name="message_action"),
]
