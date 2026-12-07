from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from .models import YouTubeVideo
from .super_dashboard_pages import SuperDashboardPageMixin


class SuperExamTutorialForm(forms.ModelForm):
    class Meta:
        model = YouTubeVideo
        fields = ["description", "url", "display_order", "is_published"]
        labels = {
            "description": "Title",
            "url": "YouTube URL",
            "display_order": "Display Order",
            "is_published": "Published",
        }
        widgets = {
            "display_order": forms.NumberInput(attrs={"min": 0}),
            "is_published": forms.CheckboxInput(),
        }
        help_texts = {
            "url": "Use a YouTube watch, youtu.be share, or embed link.",
        }

    def clean_url(self):
        value = self.cleaned_data["url"]
        if not YouTubeVideo.extract_video_id(value):
            raise forms.ValidationError(
                "Enter a valid YouTube watch, share, or embed link."
            )
        return value


class SuperExamTutorialsView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/exams/tutorials.html"
    page_title = "Exam Tutorials"
    page_description = "Manage the tutorials shown on the public TEC homepage."
    page_kicker = "Exam operations"
    active_nav = "exam_operations"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "tutorials": YouTubeVideo.objects.order_by("display_order", "pk"),
                "page_actions": [
                    {
                        "label": "Add Tutorial",
                        "url": reverse("web:super_exam_tutorial_add"),
                        "icon": "plus",
                        "tone": "primary",
                    }
                ],
            }
        )
        return context


class SuperExamTutorialFormView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/forms/tutorial.html"
    page_title = "Exam Tutorial"
    page_description = "Add or edit a tutorial for the public TEC homepage."
    page_kicker = "Exam operations"
    active_nav = "exam_operations"

    def get_object(self):
        pk = self.kwargs.get("pk")
        return get_object_or_404(YouTubeVideo, pk=pk) if pk else None

    def get_form(self, *, data=None):
        return SuperExamTutorialForm(data=data, instance=self.get_object())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        tutorial = self.get_object()
        context.update(
            {
                "form": kwargs.get("form") or self.get_form(),
                "cancel_url": reverse("web:super_exam_tutorials"),
                "page_title": "Edit Exam Tutorial" if tutorial else "Add Exam Tutorial",
            }
        )
        return context

    def post(self, request, *args, **kwargs):
        tutorial = self.get_object()
        form = SuperExamTutorialForm(data=request.POST, instance=tutorial)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request,
                f'Tutorial “{saved.description}” was saved as '
                f'{"Published" if saved.is_published else "Draft"}.',
            )
            return redirect("web:super_exam_tutorials")
        return self.render_to_response(self.get_context_data(form=form))


class SuperExamTutorialToggleView(SuperDashboardPageMixin, View):
    active_nav = "exam_operations"

    def post(self, request, pk, *args, **kwargs):
        tutorial = get_object_or_404(YouTubeVideo, pk=pk)
        tutorial.is_published = not tutorial.is_published
        tutorial.save(update_fields=["is_published"])
        state = "Published" if tutorial.is_published else "Draft"
        messages.success(request, f'Tutorial “{tutorial.description}” is now {state}.')
        return redirect("web:super_exam_tutorials")


class SuperExamTutorialDeleteView(SuperDashboardPageMixin, View):
    active_nav = "exam_operations"

    def post(self, request, pk, *args, **kwargs):
        tutorial = get_object_or_404(YouTubeVideo, pk=pk)
        title = tutorial.description
        tutorial.delete()
        messages.success(request, f'Tutorial “{title}” was deleted.')
        return redirect("web:super_exam_tutorials")
