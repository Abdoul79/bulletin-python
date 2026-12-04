"""
app.py — point d'entrée Flask (EduBulletin)
"""
import os
from dotenv import load_dotenv

load_dotenv()   # ← AVANT d'importer config : Config lit les variables d'environnement

from flask import Flask

from config import Config
from models import db, migrate
from i18n import init_babel, get_current_language, get_available_languages
from translations_manual import t
from security import init_security, apply_route_limits, is_production as _est_production
from login_guard import init_ip_ban

# ======================================
# SESSION / PROXY
# ======================================
# Le délai d'inactivité (SESSION_TIMEOUT_MINUTES, 60 par défaut), la durée maximale,
# les cookies et le ProxyFix sont gérés par security.py (init_security).
# ⚠️ Ne PAS ajouter de ProxyFix ici : il ne doit être appliqué qu'une seule fois.
#    Il est actif en production (Railway) ou si TRUST_PROXY=1.
#    C'est lui qui donne la vraie IP du visiteur (request.remote_addr), utilisée par
#    le blocage des connexions (login_guard.py) et par le rate limiting.

# Pages accessibles sans contrôle de session.
# ⚠️ 'auth.register_ecole' (page ADMIN) n'est volontairement plus dans cette liste :
# elle doit subir le timeout de session administrateur.
PUBLIC_ENDPOINTS = {
    'static',
    'language.change_language',
    # école / admin
    'auth.login', 'auth.admin_login', 'auth.index',
    'auth.logout', 'auth.admin_logout',
    'auth.ecole_register',
    'auth.mot_de_passe_oublie', 'auth.reinitialiser_mot_de_passe',
    # professeurs
    'professeurs.prof_login', 'professeurs.prof_logout',
    # vérification publique des bulletins (QR code)
    'verification.verifier_bulletin',
}


# ══════════════════════════════════════════════════════════════
#  ENVIRONNEMENT
# ══════════════════════════════════════════════════════════════

def _fallback_autorise() -> bool:
    """
    Bascule automatique sur SQLite si PostgreSQL est injoignable.
    - En local        : autorisée par défaut.
    - En production   : DÉSACTIVÉE par défaut (sinon les données seraient écrites
                        dans un fichier SQLite perdu au prochain déploiement).
    - Forçable avec la variable ALLOW_SQLITE_FALLBACK=1 / 0.
    """
    val = os.environ.get('ALLOW_SQLITE_FALLBACK')
    if val is not None:
        return val.strip().lower() in ('1', 'true', 'yes', 'oui')
    return not _est_production()


# ══════════════════════════════════════════════════════════════
#  BASE DE DONNÉES — Supabase (PostgreSQL) ou SQLite
# ══════════════════════════════════════════════════════════════

def _normaliser_uri(uri: str) -> str:
    """postgres:// → postgresql:// (SQLAlchemy exige postgresql://)"""
    if uri.startswith('postgres://'):
        uri = uri.replace('postgres://', 'postgresql://', 1)
    return uri


def test_db_connection(uri: str) -> bool:
    """Connexion rapide (5 s max). Toujours True pour SQLite."""
    if not uri.startswith('postgresql'):
        return True
    try:
        import psycopg2
        # On passe l'URI telle quelle à libpq : elle gère les mots de passe
        # encodés (%40, %23…) et sslmode, contrairement à un urlparse manuel.
        dsn = uri.replace('postgresql+psycopg2://', 'postgresql://', 1)
        conn = psycopg2.connect(dsn, connect_timeout=5)
        conn.close()
        return True
    except Exception as e:
        print(f"⚠️  Connexion DB échouée : {e}")   # l'URI n'est jamais affichée
        return False


def get_db_uri() -> str:
    uri = _normaliser_uri(os.environ.get('DATABASE_URL', '').strip())

    if not uri:
        sqlite_uri = os.environ.get('SQLITE_URL', 'sqlite:///bulletin.db')
        print(f"⚠️  Pas de DATABASE_URL → SQLite : {sqlite_uri}")
        return sqlite_uri

    # Connexion chiffrée obligatoire vers PostgreSQL / Supabase
    if uri.startswith('postgresql') and 'sslmode=' not in uri:
        uri += ('&' if '?' in uri else '?') + 'sslmode=require'

    print("🔌 Test de connexion à la base...")
    if test_db_connection(uri):
        print("✅ Base PostgreSQL disponible → connexion établie")
        return uri

    if _fallback_autorise():
        print("❌ Base INDISPONIBLE → bascule sur SQLite local")
        return 'sqlite:///bulletin_fallback.db'

    print("❌ Base INDISPONIBLE et fallback SQLite désactivé (production) : "
          "les requêtes échoueront jusqu'au retour de la base.")
    return uri


# ══════════════════════════════════════════════════════════════
#  APPLICATION
# ══════════════════════════════════════════════════════════════

def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    # ── IP bannies par l'admin : refusées sur tout le site (avant tout le reste) ──
    init_ip_ban(app)

    # ── Sécurité : cookies, CSRF, en-têtes, ProxyFix, timeout de session ──
    # (avant l'enregistrement des blueprints)
    init_security(app, public_endpoints=PUBLIC_ENDPOINTS)

    # ── Base de données ──
    db_uri = get_db_uri()
    app.config['SQLALCHEMY_DATABASE_URI'] = db_uri
    is_fallback = db_uri.startswith('sqlite')

    if db_uri.startswith('postgresql'):
        # Évite les « connection closed » après inactivité (pooler Supabase)
        opts = dict(app.config.get('SQLALCHEMY_ENGINE_OPTIONS') or {})
        opts.setdefault('pool_pre_ping', True)
        opts.setdefault('pool_recycle', 280)
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = opts
        print("✅ Base de données : Supabase (PostgreSQL)")
    else:
        print(f"⚠️  Base de données : SQLite local → {db_uri}")

    # ── Extensions ──
    db.init_app(app)
    migrate.init_app(app, db)
    init_babel(app)

    # ── Blueprints ──
    register_routes(app)

    # ── Limites de requêtes par route (après l'enregistrement des blueprints) ──
    apply_route_limits(app)

    # ── Sonde de santé (hébergeur) : sans session, sans donnée sensible ──
    @app.route('/health')
    def health():
        return 'ok', 200, {'Content-Type': 'text/plain; charset=utf-8'}

    # ── Variables disponibles dans tous les templates ──
    @app.context_processor
    def inject_conf_vars():
        return {
            't': t,
            'current_lang': get_current_language(),
            'available_languages': get_available_languages(),
            'db_fallback': is_fallback,
        }

    # ── Création des tables manquantes ──
    # (n'ajoute JAMAIS de colonnes à une table existante → utiliser flask db / SQL)
    # Crée notamment la table login_attempt (blocage des connexions par IP)
    # si le modèle LoginAttempt est défini dans models.py.
    with app.app_context():
        try:
            db.create_all()
            print("✅ Tables vérifiées / créées")
        except Exception as e:
            print(f"❌ Erreur création tables : {e}")

    return app


def register_routes(app):
    """
    Un import qui échoue fait planter le démarrage avec l'erreur complète
    (au lieu de lancer un site sans routes qui répond 404 partout).
    """
    from routes.search       import search_bp
    from routes.auth         import auth_bp
    from routes.main         import main_bp
    from routes.classe       import classe_bp
    from routes.eleve        import eleve_bp
    from routes.matiere      import matiere_bp
    from routes.notes        import notes_bp
    from routes.pdf          import pdf_bp, pdf_ar_bp
    from routes.language     import language_bp
    from routes.paiements    import paiements_bp
    from routes.analytics    import analytics_bp
    from routes.absences     import absences_bp
    from routes.verification import verification_bp
    from routes.professeurs  import professeurs_bp

    for bp in (search_bp, auth_bp, main_bp, classe_bp, eleve_bp, matiere_bp,
               notes_bp, pdf_bp, pdf_ar_bp, language_bp, paiements_bp,
               analytics_bp, absences_bp, verification_bp, professeurs_bp):
        app.register_blueprint(bp)

    print("✅ Tous les blueprints enregistrés")


# ── IMPORTANT : variable app accessible par gunicorn ──
app = create_app()

if __name__ == '__main__':
    # Débogueur actif uniquement en local, jamais en production
    debug = not _est_production()
    print("🚀 Application démarrée sur http://127.0.0.1:5000")
    app.run(host='127.0.0.1', debug=debug)