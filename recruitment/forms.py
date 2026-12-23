from django import forms

from .models import TutorApplication


class TutorApplicationForm(forms.ModelForm):
    class Meta:
        model = TutorApplication
        fields = (
            "subject",
            "full_name",
            "email",
            "whatsapp_number",
            "years_of_experience",
            "demo_video",
            "cv_link",
        )
        widgets = {
            "whatsapp_number": forms.TextInput(
                attrs={"placeholder": "With country code, e.g. +234"}
            ),
            "years_of_experience": forms.NumberInput(attrs={"min": 0}),
            "demo_video": forms.URLInput(attrs={"placeholder": "https://..."}),
            "cv_link": forms.URLInput(
                attrs={
                    "placeholder": "https://drive.google.com/...",
                    "autocomplete": "url",
                }
            ),
        }

    def __init__(self, *args, subject_queryset, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["subject"].queryset = subject_queryset
        self.fields["cv_link"].required = True
        self.fields["cv_link"].label = "CV link"
        self.fields["cv_link"].help_text = (
            "Paste a share link to your CV from Google Drive, Dropbox, or "
            "OneDrive. Set access to “Anyone with the link can view” so our "
            "recruitment team can open it."
        )
