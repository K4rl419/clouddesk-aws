import sys
import boto3
from botocore.exceptions import ClientError, NoCredentialsError

REGION = "us-east-1"
TABLE_NAME = "CloudDeskTickets"
FUNCTION_NAME = "CloudDeskAPI"


def main():
    try:
        account_id = boto3.client("sts", region_name=REGION).get_caller_identity()["Account"]
    except (NoCredentialsError, ClientError) as exc:
        print(f"[ERROR] Credenciales inválidas o expiradas: {exc}")
        sys.exit(1)

    bucket_name = f"clouddesk-app-{account_id}"
    s3 = boto3.client("s3", region_name=REGION)
    lam = boto3.client("lambda", region_name=REGION)
    ddb = boto3.client("dynamodb", region_name=REGION)
    logs = boto3.client("logs", region_name=REGION)

    print(f"\n=== Eliminando recursos de CloudDesk (Cuenta {account_id}) ===\n")

    # 1. Vaciar y eliminar S3
    try:
        listed = s3.list_objects_v2(Bucket=bucket_name)
        objects = [{"Key": o["Key"]} for o in listed.get("Contents", [])]
        if objects:
            s3.delete_objects(Bucket=bucket_name, Delete={"Objects": objects})
        s3.delete_bucket(Bucket=bucket_name)
        print(f"[OK] Bucket S3 '{bucket_name}' eliminado.")
    except ClientError as exc:
        print(f"[INFO] S3: {exc.response['Error']['Code']}")

    # 2. Eliminar Function URL y Lambda
    try:
        lam.delete_function_url_config(FunctionName=FUNCTION_NAME)
    except ClientError:
        pass

    try:
        lam.delete_function(FunctionName=FUNCTION_NAME)
        print(f"[OK] Función Lambda '{FUNCTION_NAME}' eliminada.")
    except ClientError as exc:
        print(f"[INFO] Lambda: {exc.response['Error']['Code']}")

    # 3. Eliminar tabla DynamoDB
    try:
        ddb.delete_table(TableName=TABLE_NAME)
        print(f"[OK] Tabla DynamoDB '{TABLE_NAME}' eliminada.")
    except ClientError as exc:
        print(f"[INFO] DynamoDB: {exc.response['Error']['Code']}")

    # 4. Eliminar logs de CloudWatch
    try:
        logs.delete_log_group(logGroupName=f"/aws/lambda/{FUNCTION_NAME}")
        print(f"[OK] Grupo de logs '/aws/lambda/{FUNCTION_NAME}' eliminado.")
    except ClientError as exc:
        print(f"[INFO] CloudWatch: {exc.response['Error']['Code']}")

    print("\nLimpieza finalizada.\n")


if __name__ == "__main__":
    main()