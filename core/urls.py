from django.urls import path
from . import views
urlpatterns=[
    path('',views.home,name='home'),
    path('documents/',views.library,name='library'),
    path('documents/<int:pk>/pdf/',views.pdf,name='pdf'),
    path('documents/<int:pk>/metadata/',views.metadata,name='metadata'),
    path('ontologies/',views.ontologies,name='ontologies'),
    path('projects/create/',views.create_project,name='create_project'),
    path('projects/<int:pk>/',views.project,name='project'),
    path('projects/<int:pk>/add/',views.add_documents,name='add_documents'),
    path('projects/<int:pk>/run/',views.queue_project,name='queue_project'),
    path('targets/<int:pk>/',views.target,name='target'),
    path('targets/<int:pk>/run/',views.queue_target,name='queue_target'),
    path('results/<int:pk>/',views.result,name='result'),
    path('results/<int:pk>/edit/',views.edit_chunks,name='edit_chunks'),
    path('results/<int:pk>/activate/',views.activate,name='activate'),
    path('results/<int:pk>/json/',views.result_json,name='result_json'),
    path('runs/<int:pk>/',views.run,name='run'),
    path('runs/<int:pk>/cancel/',views.cancel,name='cancel'),
]
