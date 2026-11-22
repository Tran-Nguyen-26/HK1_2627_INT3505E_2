import uuid


def v1_create_order(body):
    return {"order_id": str(uuid.uuid4()), "account_id": body.get("account_id"),
            "status": "created", "schema": "v1"}


def v2_create_order(body):
    return {"data": {"id": str(uuid.uuid4()), "account_id": body.get("account_id"),
                     "status": "created", "items": body.get("items", [])},
            "schema": "v2"}
