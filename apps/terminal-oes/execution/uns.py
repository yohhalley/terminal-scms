from django.conf import settings


def site_root(site):
    return f"{settings.SITE_UNS_ROOT}/{site.enterprise.code}/{site.code}"


def execution_event_topic(site, order_id):
    return f"{site_root(site)}/oes/orders/{order_id}/execution"


def equipment_state_topic(site, che_id):
    """Slice 0 (K12): ``scms.equipment.state_changed.v1`` topic of one CHE."""
    return f"{site_root(site)}/oes/equipment/{che_id}/state-changed"


def subscriptions():
    site_namespace = settings.SITE_UNS_ROOT
    return [
        (f"{site_namespace}/+/+/tos/orders/+/released", 1),
        (f"{site_namespace}/+/+/tos/site/created", 1),
        (f"{site_namespace}/+/+/tos/configuration/published", 1),
        # D-127: carrier visit status (dispatch refuses visits no longer In Operation).
        (f"{site_namespace}/+/+/tos/carrier-visits/+/status-changed", 1),
        ("spBv1.0/+/NBIRTH/+", 1),
        ("spBv1.0/+/NDEATH/+", 1),
        ("spBv1.0/+/NDATA/+", 1),
        ("spBv1.0/+/DBIRTH/+/+", 1),
        ("spBv1.0/+/DDEATH/+/+", 1),
        ("spBv1.0/+/DDATA/+/+", 1),
    ]
