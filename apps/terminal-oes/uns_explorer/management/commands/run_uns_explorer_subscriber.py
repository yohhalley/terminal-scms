from django.core.management.base import BaseCommand

from uns_explorer.subscriber import UnsExplorerSubscriber


class Command(BaseCommand):
    help = "Plan 1 UNS Explorer: read-only broker subscriber + periodic retained scan (never publishes)."

    def handle(self, *args, **options):
        self.stdout.write("UNS Explorer subscriber starting (read-only).")
        UnsExplorerSubscriber().run_forever()
