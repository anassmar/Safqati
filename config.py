import os
from dotenv import load_dotenv

load_dotenv()


class Settings:

    # Base de données & Celery
    DATABASE_URL: str = os.environ["DATABASE_URL"]
    CELERY_BROKER_URL: str = os.environ["CELERY_BROKER_URL"]
    CELERY_RESULT_BACKEND: str = os.environ["CELERY_RESULT_BACKEND"]

    # Scraping MarcheFacile
    URL_LOGIN: str = "https://marchefacile.ma/connexion"
    URL_RECHERCHE: str = "https://marchefacile.ma/marches"

    MARCHEFACILE_EMAIL: str = os.environ["MARCHEFACILE_EMAIL"]
    MARCHEFACILE_PASSWORD: str = os.environ["MARCHEFACILE_PASSWORD"]

    # Dossier de téléchargement (monté en volume dans Docker)
    DOSSIER_TELECHARGEMENT: str = os.getenv(
        "DOSSIER_TELECHARGEMENT",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "dce_telecharges"),
    )

    # Authentification JWT
    SECRET_KEY: str = os.environ["SECRET_KEY"]
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60

    # Stockage MinIO
    MINIO_ENDPOINT: str = os.environ["MINIO_ENDPOINT"]
    MINIO_ACCESS_KEY: str = os.environ["MINIO_ACCESS_KEY"]
    MINIO_SECRET_KEY: str = os.environ["MINIO_SECRET_KEY"]
    MINIO_BUCKET: str = os.environ["MINIO_BUCKET"]

    # Notifications SMTP
    SMTP_HOST: str = os.environ["SMTP_HOST"]
    SMTP_PORT: int = int(os.environ["SMTP_PORT"])
    SMTP_USER: str = os.environ["SMTP_USER"]
    SMTP_PASSWORD: str = os.environ["SMTP_PASSWORD"]
    SMTP_FROM_NAME: str = os.environ["SMTP_FROM_NAME"]


    # Extraction IA / LLM (Binôme 3)
    OLLAMA_HOST: str = os.getenv("OLLAMA_HOST", "http://localhost:11434")
    OLLAMA_MODEL: str = os.getenv("OLLAMA_MODEL", "llama3.2:3b")

    GROQ_API_KEY: str = os.environ["GROQ_API_KEY"]
    GROQ_MODEL: str = os.environ["GROQ_MODEL"]

settings = Settings()

os.makedirs(settings.DOSSIER_TELECHARGEMENT, exist_ok=True)