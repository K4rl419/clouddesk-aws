import io
import json
import sys
import time
import zipfile
from pathlib import Path

import boto3
from botocore.exceptions import ClientError, NoCredentialsError

REGION = "us-east-1"
TABLE_NAME = "CloudDeskTickets"
FAIL_TABLE_NAME = "TablaInexistente-FalloSimulado"
FUNCTION_NAME = "CloudDeskAPI"
BASE_DIR = Path(__file__).parent


def get_aws_context():
    try:
        sts = boto3.client("sts", region_name=REGION)
        account_id = sts.get_caller_identity()["Account"]
    except (NoCredentialsError, ClientError) as exc:
        print("\n[ERROR] No se pudieron validar tus credenciales de AWS.")
        print("Asegúrate de haber iniciado tu Learner Lab y copiado el bloque [default] en ~/.aws/credentials.")
        print(f"Detalle: {exc}\n")
        sys.exit(1)

    return {
        "account_id": account_id,
        "role_arn": f"arn:aws:iam::{account_id}:role/LabRole",
        "bucket_name": f"clouddesk-app-{account_id}",
    }


def wait_lambda_ready(lam):
    waiter = lam.get_waiter("function_updated_v2")
    waiter.wait(FunctionName=FUNCTION_NAME)


def ensure_dynamodb(ddb):
    print(f"1/5 Verificando tabla DynamoDB '{TABLE_NAME}'...")
    try:
        ddb.create_table(
            TableName=TABLE_NAME,
            KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        print("    Creando tabla (esperando estado ACTIVE)...")
        ddb.get_waiter("table_exists").wait(TableName=TABLE_NAME)
        print("    Tabla creada y activa.")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceInUseException":
            print("    La tabla ya existe. Continuando.")
        else:
            raise


def ensure_s3_bucket(s3, bucket_name):
    print(f"2/5 Configurando bucket S3 '{bucket_name}'...")
    try:
        s3.create_bucket(Bucket=bucket_name)
        print("    Bucket creado.")
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            print("    El bucket ya existe. Actualizando configuración.")
        else:
            raise

    # Permitir acceso público solo para el sitio web estático (index.html)
    s3.put_public_access_block(
        Bucket=bucket_name,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": False,
            "IgnorePublicAcls": False,
            "BlockPublicPolicy": False,
            "RestrictPublicBuckets": False,
        },
    )

    s3.put_bucket_website(
        Bucket=bucket_name,
        WebsiteConfiguration={"IndexDocument": {"Suffix": "index.html"}},
    )

    # Política de mínimo privilegio: expone solo index.html y protege fallback/*
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "PublicReadIndexOnly",
                "Effect": "Allow",
                "Principal": "*",
                "Action": "s3:GetObject",
                "Resource": f"arn:aws:s3:::{bucket_name}/index.html",
            }
        ],
    }
    s3.put_bucket_policy(Bucket=bucket_name, Policy=json.dumps(policy))
    print("    Sitio estático habilitado (carpeta fallback/ permanece privada).")


def build_lambda_zip():
    src = BASE_DIR / "lambda_function.py"
    if not src.exists():
        print("[ERROR] No se encontró lambda_function.py en la carpeta actual.")
        sys.exit(1)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(src, arcname="lambda_function.py")
    return buf.getvalue()


def ensure_lambda(lam, role_arn, bucket_name):
    print(f"3/5 Desplegando función Lambda '{FUNCTION_NAME}' con LabRole...")
    zip_bytes = build_lambda_zip()
    env_vars = {"Variables": {"TABLE_NAME": TABLE_NAME, "BUCKET_NAME": bucket_name}}

    try:
        lam.create_function(
            FunctionName=FUNCTION_NAME,
            Runtime="python3.12",
            Role=role_arn,
            Handler="lambda_function.lambda_handler",
            Code={"ZipFile": zip_bytes},
            Timeout=15,
            MemorySize=128,
            Environment=env_vars,
            Description="Backend Serverless CloudDesk con resiliencia S3",
        )
        lam.get_waiter("function_active_v2").wait(FunctionName=FUNCTION_NAME)
        print("    Función Lambda creada.")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceConflictException":
            print("    La función ya existe. Actualizando código y configuración...")
            wait_lambda_ready(lam)
            lam.update_function_code(FunctionName=FUNCTION_NAME, ZipFile=zip_bytes)
            wait_lambda_ready(lam)
            lam.update_function_configuration(
                FunctionName=FUNCTION_NAME,
                Runtime="python3.12",
                Timeout=15,
                MemorySize=128,
                Environment=env_vars,
            )
            wait_lambda_ready(lam)
            print("    Función actualizada.")
        else:
            raise


def ensure_function_url(lam):
    print("4/5 Configurando Lambda Function URL pública con CORS...")
    cors_cfg = {
        "AllowOrigins": ["*"],
        "AllowMethods": ["*"],
        "AllowHeaders": ["*"],
    }
    try:
        resp = lam.create_function_url_config(
            FunctionName=FUNCTION_NAME,
            AuthType="NONE",
            Cors=cors_cfg,
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceConflictException":
            resp = lam.update_function_url_config(
                FunctionName=FUNCTION_NAME,
                AuthType="NONE",
                Cors=cors_cfg,
            )
        else:
            raise

    # AWS requiere ambos permisos para URLs públicas (InvokeFunctionUrl + InvokeFunction)
    permissions = [
        {
            "StatementId": "AllowPublicFunctionUrl",
            "Action": "lambda:InvokeFunctionUrl",
            "Principal": "*",
            "FunctionUrlAuthType": "NONE",
        },
        {
            "StatementId": "AllowPublicInvokeViaUrl",
            "Action": "lambda:InvokeFunction",
            "Principal": "*",
            "InvokedViaFunctionUrl": True,
        },
    ]
    for perm in permissions:
        try:
            lam.add_permission(FunctionName=FUNCTION_NAME, **perm)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceConflictException":
                raise

    url = resp["FunctionUrl"].rstrip("/")
    print(f"    API HTTPS lista: {url}")
    return url


def upload_frontend(s3, bucket_name, api_url):
    print("5/5 Inyectando URL de API y subiendo index.html a S3...")
    html_path = BASE_DIR / "index.html"
    if not html_path.exists():
        print("[ERROR] No se encontró index.html en la carpeta actual.")
        sys.exit(1)

    html = html_path.read_text(encoding="utf-8").replace("__API_URL__", api_url)
    s3.put_object(
        Bucket=bucket_name,
        Key="index.html",
        Body=html.encode("utf-8"),
        ContentType="text/html; charset=utf-8",
        CacheControl="no-cache",
    )


def simulate_outage(lam, bucket_name):
    print("\n[SIMULACIÓN DE FALLO] Apuntando Lambda a una tabla DynamoDB inexistente...")
    lam.update_function_configuration(
        FunctionName=FUNCTION_NAME,
        Environment={"Variables": {"TABLE_NAME": FAIL_TABLE_NAME, "BUCKET_NAME": bucket_name}},
    )
    wait_lambda_ready(lam)
    print("Listo. Ahora crea un ticket en la web para comprobar el respaldo automático en S3.")
    print("Para volver a la normalidad y recuperar respaldos, ejecuta: python deploy.py --restaurar\n")


def restore_and_recover(lam, s3, ddb_res, bucket_name):
    print("\n[RESTAURACIÓN] Reconectando Lambda con la tabla real de DynamoDB...")
    lam.update_function_configuration(
        FunctionName=FUNCTION_NAME,
        Environment={"Variables": {"TABLE_NAME": TABLE_NAME, "BUCKET_NAME": bucket_name}},
    )
    wait_lambda_ready(lam)

    print("Buscando tickets respaldados en s3://" + bucket_name + "/fallback/ ...")
    listed = s3.list_objects_v2(Bucket=bucket_name, Prefix="fallback/")
    objects = listed.get("Contents", [])

    if not objects:
        print("No había respaldos pendientes. Servicio restaurado normalmente.\n")
        return

    table = ddb_res.Table(TABLE_NAME)
    recovered = 0
    for obj in objects:
        key = obj["Key"]
        if not key.endswith(".json"):
            continue
        raw = s3.get_object(Bucket=bucket_name, Key=key)["Body"].read().decode("utf-8")
        ticket = json.loads(raw)
        table.put_item(Item=ticket)
        s3.delete_object(Bucket=bucket_name, Key=key)
        recovered += 1
        print(f"    Recuperado en DynamoDB: {ticket.get('id')} ({key})")

    print(f"Restauración completada: {recovered} ticket(s) recuperado(s) sin pérdida de datos.\n")


def main():
    ctx = get_aws_context()
    ddb = boto3.client("dynamodb", region_name=REGION)
    ddb_res = boto3.resource("dynamodb", region_name=REGION)
    s3 = boto3.client("s3", region_name=REGION)
    lam = boto3.client("lambda", region_name=REGION)

    if "--simular-fallo" in sys.argv:
        simulate_outage(lam, ctx["bucket_name"])
        return

    if "--restaurar" in sys.argv:
        restore_and_recover(lam, s3, ddb_res, ctx["bucket_name"])
        return

    start = time.time()
    print(f"\n=== Desplegando CloudDesk en AWS (Cuenta {ctx['account_id']} | Región {REGION}) ===\n")
    ensure_dynamodb(ddb)
    ensure_s3_bucket(s3, ctx["bucket_name"])
    ensure_lambda(lam, ctx["role_arn"], ctx["bucket_name"])
    api_url = ensure_function_url(lam)
    upload_frontend(s3, ctx["bucket_name"], api_url)

    web_url = f"http://{ctx['bucket_name']}.s3-website-{REGION}.amazonaws.com"
    elapsed = round(time.time() - start, 1)

    print("\n" + "=" * 65)
    print(f"DESPLIEGUE COMPLETADO EN {elapsed}s")
    print("=" * 65)
    print(f"App Web (S3)   : {web_url}")
    print(f"API (Lambda)   : {api_url}")
    print(f"Tabla DynamoDB : {TABLE_NAME}")
    print(f"Logs CloudWatch: /aws/lambda/{FUNCTION_NAME}")
    print("=" * 65 + "\n")


if __name__ == "__main__":
    main()