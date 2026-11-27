# CloudDesk — Gestor de Incidencias Serverless en AWS

Aplicación web 100% Serverless para la gestión de tickets e incidencias, desplegada automáticamente en AWS mediante Python (`boto3`) sin configuración manual en consola.

## Arquitectura y Servicios AWS

- **Amazon S3:** Alojamiento de sitio web estático (`index.html`) y almacenamiento privado de respaldos de contingencia (`fallback/`).
- **AWS Lambda (Python 3.12 + Function URL):** Backend CRUD con soporte CORS y manejo de fallos.
- **Amazon DynamoDB (On-Demand):** Base de datos NoSQL para persistencia de tickets.
- **Amazon CloudWatch:** Registro automático de trazas de ejecución y eventos de error.

## Estructura del Repositorio

```text
clouddesk-aws/
├── deploy.py           # Infraestructura como Código (despliegue, simulación de fallo y recuperación)
├── destroy.py          # Eliminación completa de recursos en AWS
├── lambda_function.py  # Lógica del backend Serverless con fallback a S3
├── index.html          # Interfaz web (HTML, Tailwind CSS, JS con caché offline)
└── README.md           # Documentación rápida