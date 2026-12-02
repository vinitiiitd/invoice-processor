"""Load explicitly mounted secret files once at process startup; never print values."""
import os
from pathlib import Path
from urllib.parse import quote

KEYS=('WORKFLOW_API_TOKEN','REVIEW_PASSWORD','ANTHROPIC_API_KEY','NVIDIA_API_KEY')


def load_secret_environment():
    for key in KEYS:
        location=os.getenv(key+'_FILE')
        if location:
            value=Path(location).read_text().rstrip('\r\n')
            if value: os.environ[key]=value
            else: os.environ.pop(key,None)
    password_file=os.getenv('DATABASE_PASSWORD_FILE')
    if password_file:
        password=Path(password_file).read_text().rstrip('\r\n')
        if not password: raise RuntimeError('Database password file is empty')
        user=quote(os.getenv('DATABASE_USER','invoice'),safe='')
        host=os.getenv('DATABASE_HOST','postgres')
        port=int(os.getenv('DATABASE_PORT','5432'))
        name=quote(os.getenv('DATABASE_NAME','invoice_processor'),safe='')
        os.environ['DATABASE_URL']=f'postgresql+psycopg://{user}:{quote(password,safe="")}@{host}:{port}/{name}'
