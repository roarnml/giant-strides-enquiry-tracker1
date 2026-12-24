from django.urls import path

from . import views

app_name = "tracker"

urlpatterns = [
    path("", views.enquiry_create, name="enquiry_create"),
    path("thank-you/", views.thank_you, name="thank_you"),
    path("policy", views.privacy_policy, name="privacy_policy"),
    path("policy/", views.privacy_policy, name="privacy_policy_slash"),
    path("terms", views.terms_of_service, name="terms_of_service"),
    path("terms/", views.terms_of_service, name="terms_of_service_slash"),
]
