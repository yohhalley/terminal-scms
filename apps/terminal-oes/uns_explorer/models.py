"""Plan 1 UNS Explorer cache tables (design v0.2 §3.1-§3.6).

A separate app label, so `execution.scenarios.reset_execution_tables` (which
empties every `execution` table) keeps these rows across a scenario reset:
pre-reset messages are flagged, never deleted (§3.6). Only the
`run_uns_explorer_subscriber` process writes here; gunicorn only reads.
"""
from django.db import models


class UnsTopic(models.Model):
    topic = models.CharField(max_length=1024, unique=True)
    # QA M-2 on #185: NUL replaced or >1024 chars shortened (+hash); flagged.
    topic_truncated = models.BooleanField(default=False)
    kind = models.CharField(max_length=32)
    first_seen_at = models.DateTimeField(blank=True, null=True)
    last_seen_at = models.DateTimeField(blank=True, null=True, db_index=True)
    message_count = models.PositiveBigIntegerField(default=0)
    last_payload = models.JSONField(blank=True, null=True)
    last_payload_size = models.PositiveIntegerField(blank=True, null=True)
    last_payload_truncated = models.BooleanField(default=False)
    last_decode_status = models.CharField(max_length=20, blank=True)
    last_reset_epoch = models.CharField(max_length=64, blank=True)
    last_qos = models.PositiveSmallIntegerField(blank=True, null=True)
    last_retain_flag = models.BooleanField(default=False)
    # Owned only by the periodic cold scan (§3.2).
    retained = models.BooleanField(default=False, db_index=True)
    retained_payload = models.JSONField(blank=True, null=True)
    retained_payload_size = models.PositiveIntegerField(blank=True, null=True)
    retained_payload_truncated = models.BooleanField(default=False)
    retained_decode_status = models.CharField(max_length=20, blank=True)
    retained_reset_epoch = models.CharField(max_length=64, blank=True)
    retained_checked_at = models.DateTimeField(blank=True, null=True)
    retained_since = models.DateTimeField(blank=True, null=True)
    # Stored anomaly (policy violation, undecodable, ...) so eviction keeps flagged topics.
    anomaly = models.BooleanField(default=False, db_index=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        ordering = ["topic"]

    def __str__(self):
        return self.topic


class UnsMessage(models.Model):
    topic = models.ForeignKey(UnsTopic, related_name="messages", on_delete=models.CASCADE)
    received_at = models.DateTimeField()
    qos = models.PositiveSmallIntegerField(default=0)
    retain = models.BooleanField(default=False)
    payload = models.JSONField(blank=True, null=True)
    payload_size = models.PositiveIntegerField(default=0)
    payload_truncated = models.BooleanField(default=False)
    decode_status = models.CharField(max_length=20)
    reset_epoch = models.CharField(max_length=64, blank=True)

    class Meta:
        indexes = [models.Index(fields=["topic", "-id"], name="uns_message_topic_recent")]


class UnsSparkplugEntity(models.Model):
    """Last birth / data / death per Sparkplug node (device_id "") or device."""

    group_id = models.CharField(max_length=160)
    node_id = models.CharField(max_length=160)
    device_id = models.CharField(max_length=160, blank=True)
    last_birth = models.JSONField(blank=True, null=True)
    last_birth_at = models.DateTimeField(blank=True, null=True)
    birth_bdseq = models.CharField(max_length=40, blank=True)
    last_data = models.JSONField(blank=True, null=True)
    last_data_at = models.DateTimeField(blank=True, null=True)
    last_death_at = models.DateTimeField(blank=True, null=True)
    online = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["group_id", "node_id", "device_id"], name="uns_sparkplug_entity_unique"),
        ]


class UnsExplorerState(models.Model):
    """Singleton (pk=1) heartbeat row of the subscriber process."""

    heartbeat_at = models.DateTimeField(blank=True, null=True)
    connected = models.BooleanField(default=False)
    subscriber_started_at = models.DateTimeField(blank=True, null=True)
    last_retained_scan_at = models.DateTimeField(blank=True, null=True)
    truncated_counts = models.JSONField(default=dict, blank=True)
