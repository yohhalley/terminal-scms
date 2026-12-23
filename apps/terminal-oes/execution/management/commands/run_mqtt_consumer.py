import logging

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections

from execution.mqtt import connect, create_client
from execution.services.auto_dispatch import (
    CoalescingAutoDispatchWorker,
    use_coalescing_dispatcher,
)
from execution.services import auto_dispatch as auto_dispatch_service
from execution.services.messages import process_message
from execution.uns import subscriptions


logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Consume released orders, equipment state and command results from the UNS."

    def handle(self, *args, **options):
        client = create_client("consumer", host_application=True, persistent_session=True)
        client.reconnect_delay_set(min_delay=1, max_delay=30)

        def on_connect(connected_client, userdata, flags, reason_code, properties):
            if reason_code.is_failure:
                logger.error("MQTT connection failed: %s", reason_code)
                return
            connected_client.publish(
                f"spBv1.0/STATE/{settings.SPARKPLUG_HOST_ID}",
                "ONLINE",
                qos=1,
                retain=True,
            )
            for topic, qos in subscriptions():
                connected_client.subscribe(topic, qos=qos)
                self.stdout.write(f"Subscribed: {topic}")

        def on_disconnect(connected_client, userdata, disconnect_flags, reason_code, properties):
            if getattr(reason_code, "is_failure", False):
                logger.warning("OES MQTT consumer disconnected unexpectedly: %s", reason_code)

        def on_message(connected_client, userdata, message):
            try:
                close_old_connections()
                process_message(message.topic, message.payload)
            except Exception:
                logger.exception("Unable to process MQTT message on %s", message.topic)
            finally:
                close_old_connections()

        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        client.on_message = on_message
        connect(client, retry=True)
        self.stdout.write(self.style.SUCCESS("OES MQTT consumer connected."))

        worker = CoalescingAutoDispatchWorker()
        # D-138 Track 2: periodic safety net for orders held by the dispatch window.
        worker.set_window_retry_source(auto_dispatch_service.window_retry_delays)
        worker.start()
        try:
            with use_coalescing_dispatcher(worker):
                client.loop_forever(retry_first_connection=True)
        except KeyboardInterrupt:
            self.stdout.write("Stopping OES MQTT consumer.")
        finally:
            worker.stop(timeout=5.0)
            client.publish(
                f"spBv1.0/STATE/{settings.SPARKPLUG_HOST_ID}",
                "OFFLINE",
                qos=1,
                retain=True,
            ).wait_for_publish(timeout=5)
            client.disconnect()
