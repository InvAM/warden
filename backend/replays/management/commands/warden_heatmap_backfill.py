"""Recompute heatmap points for replays stored before heatmaps existed (safe to run again)."""

from django.core.management.base import BaseCommand

from replays.heatmap import rebuild
from replays.models import Replay


class Command(BaseCommand):
    help = "Rebuild heatmap points (clicks, scroll depth) from the stored replay segments."

    def add_arguments(self, parser):
        parser.add_argument("--project", type=int, help="Only this project id.")

    def handle(self, *args, project=None, **options):
        replays = Replay.objects.all()
        if project:
            replays = replays.filter(project_id=project)
        done = points = 0
        for replay in replays.iterator():
            points += rebuild(replay)
            done += 1
        self.stdout.write(self.style.SUCCESS(f"{done} grabaciones procesadas, {points} clics."))
