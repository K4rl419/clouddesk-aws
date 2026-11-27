import base64
import json
import logging
import os
import uuid
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

dynamodb = boto3.resource("dynamodb")
s3 = boto3.client("s3")


def build_response(status_code, payload):
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(payload, ensure_ascii=False),
    }


def parse_body(event):
    raw = event.get("body")
    if not raw:
        return {}
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {}


def lambda_handler(event, context):
    table_name = os.environ.get("TABLE_NAME", "CloudDeskTickets")
    bucket_name = os.environ.get("BUCKET_NAME", "")
    table = dynamodb.Table(table_name)

    method = event.get("requestContext", {}).get("http", {}).get("method", "GET").upper()
    query_params = event.get("queryStringParameters") or {}
    body = parse_body(event)

    logger.info("Solicitud recibida: %s | Tabla destino: %s", method, table_name)

    if method == "OPTIONS":
        return build_response(200, {"ok": True})

    # 1. LISTAR TICKETS
    if method == "GET":
        try:
            result = table.scan()
            items = result.get("Items", [])
            items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
            return build_response(200, {"status": "ok", "tickets": items})
        except ClientError as exc:
            logger.error("FALLO DYNAMODB EN GET (%s): %s", table_name, exc)
            return build_response(
                503,
                {
                    "status": "degraded",
                    "error": "Base de datos temporalmente inaccesible. Modo contingencia activo.",
                    "tickets": [],
                },
            )

    # 2. CREAR TICKET (con fallback automatico a S3 si DynamoDB falla)
    if method == "POST":
        title = (body.get("title") or "").strip()
        if not title:
            return build_response(400, {"error": "El campo 'title' es obligatorio."})

        ticket = {
            "id": f"TCK-{uuid.uuid4().hex[:6].upper()}",
            "title": title,
            "description": (body.get("description") or "").strip(),
            "category": body.get("category") or "Soporte",
            "priority": body.get("priority") or "Media",
            "assignee": (body.get("assignee") or "Sin asignar").strip(),
            "status": "Abierto",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

        try:
            table.put_item(Item=ticket)
            logger.info("Ticket creado en DynamoDB: %s", ticket["id"])
            return build_response(201, {"status": "ok", "ticket": ticket})
        except ClientError as exc:
            logger.error("FALLO DYNAMODB EN POST (%s): %s", table_name, exc)
            backup_key = f"fallback/{ticket['id']}.json"
            try:
                s3.put_object(
                    Bucket=bucket_name,
                    Key=backup_key,
                    Body=json.dumps(ticket, ensure_ascii=False, indent=2).encode("utf-8"),
                    ContentType="application/json",
                )
                logger.warning("CONTINGENCIA ACTIVADA: ticket respaldado en s3://%s/%s", bucket_name, backup_key)
                return build_response(
                    202,
                    {
                        "status": "fallback_s3",
                        "message": "DynamoDB no respondió. Ticket respaldado de forma segura en Amazon S3.",
                        "backup_key": backup_key,
                        "ticket": ticket,
                    },
                )
            except ClientError as s3_exc:
                logger.critical("FALLO EN RESPALDO S3: %s", s3_exc)
                return build_response(500, {"error": "Fallo tanto en DynamoDB como en el respaldo S3."})

    # 3. ACTUALIZAR ESTADO
    if method == "PUT":
        ticket_id = body.get("id")
        new_status = body.get("status")
        if not ticket_id or new_status not in ("Abierto", "En progreso", "Resuelto"):
            return build_response(400, {"error": "Se requiere 'id' y un 'status' válido."})

        try:
            table.update_item(
                Key={"id": ticket_id},
                UpdateExpression="SET #st = :val",
                ExpressionAttributeNames={"#st": "status"},
                ExpressionAttributeValues={":val": new_status},
            )
            logger.info("Ticket %s actualizado a %s", ticket_id, new_status)
            return build_response(200, {"status": "ok", "id": ticket_id, "new_status": new_status})
        except ClientError as exc:
            logger.error("FALLO DYNAMODB EN PUT: %s", exc)
            return build_response(503, {"error": "No se pudo actualizar porque DynamoDB no responde."})

    # 4. ELIMINAR TICKET
    if method == "DELETE":
        ticket_id = query_params.get("id") or body.get("id")
        if not ticket_id:
            return build_response(400, {"error": "Falta el parámetro 'id'."})

        try:
            table.delete_item(Key={"id": ticket_id})
            logger.info("Ticket eliminado: %s", ticket_id)
            return build_response(200, {"status": "ok", "deleted": ticket_id})
        except ClientError as exc:
            logger.error("FALLO DYNAMODB EN DELETE: %s", exc)
            return build_response(503, {"error": "No se pudo eliminar porque DynamoDB no responde."})

    return build_response(405, {"error": f"Método {method} no permitido."})
