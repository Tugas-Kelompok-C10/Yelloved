from django.urls import path

from .api_views import ItemDetailView, ItemListView

app_name = 'items_api'

urlpatterns = [
    path('', ItemListView.as_view(), name='item_list'),
    path('<int:pk>/', ItemDetailView.as_view(), name='item_detail'),
]
