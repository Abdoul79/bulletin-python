import os
from dotenv import load_dotenv

load_dotenv()  # charge le fichier .env


import os
from dotenv import load_dotenv

load_dotenv()  # charge le fichier .env


class Config:
    # ── Clé secrète Flask ──────────────────────────────
    # AUCUNE valeur par défaut : une clé connue permettrait de fabriquer de fausses
    # sessions (ex. se faire passer pour n'importe quelle école ou pour l'admin).
    # La clé doit venir de l'environnement (.env en local, Variables sur Railway),
    # dans la variable FLASK_SECRET_KEY (distincte de toute clé Supabase).
    # Si elle est absente : clé aléatoire temporaire en local, refus de démarrer en production
    # (voir security.init_security).
    SECRET_KEY = os.environ.get('FLASK_SECRET_KEY')

    # ── Base de données ────────────────────────────────
    _db_url = os.environ.get('DATABASE_URL', '')

    # Supabase/Heroku utilisent parfois "postgres://" → on corrige en "postgresql://"
    if _db_url.startswith('postgres://'):
        _db_url = _db_url.replace('postgres://', 'postgresql://', 1)

    SQLALCHEMY_DATABASE_URI = _db_url if _db_url else 'sqlite:///bulletin.db'
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {'pool_pre_ping': True}

    # ── Upload fichiers ────────────────────────────────
    UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'img')
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024  # 5 Mo max (logos uniquement)