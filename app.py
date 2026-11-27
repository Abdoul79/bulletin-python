"""
app.py — point d'entrée Flask (EduBulletin)
"""
import os
from dotenv import load_dotenv

load_dotenv()   # ← AVANT d'importer config : Config lit les variables d'environnement

from datetime import datetime, timedelta
from flask import Flask, session, redirect, url_for, request, flash
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config
from models import db, migrate
from i18n import init_babel, get_current_language, get_available_languages
from translations_manual import t

# ======================================
# SESSION
# ======================================
SESSION_TIMEOUT_MINUTES = int(os.environ.get('SESSION_TIMEOUT_MINUTES', 60))

# Pages accessibles sans session valide (et qui ne déclenchent pas le timeout)
PUBLIC_ENDPOINTS = {
    'static',
    'language.change_language',
    # école / admin
    'auth.login', 'auth.admin_login', 'auth.index',
    'auth.logout', 'auth.admin_logout',
    'auth.ecole_register', 'auth.register_ecole',
    'auth.mot_de_passe_oublie', 'auth.reinitialiser_mot_de_passe',
    # professeurs
    'professeurs.prof_login', 'professeurs.prof_logout',
    # vérification publique des bulletins (QR code)
    'verification.verifier_bulletin',
}

MSG_EXPIRE = {
    'fr': "⏰ Votre session a expiré. Veuillez vous reconnecter.",
    'ar': "⏰ انتهت صلاحية الجلسة. يرجى تسجيل الدخول من جديد.",
}


# ══════════════════════════════════════════════════════════════
#  ENVIRONNEMENT
# ══════════════════════════════════════════════════════════════

def _est_production() -> bool:
    return bool(
        os.environ.get('RAILWAY_ENVIRONMENT')
        or os.environ.get('RAILWAY_PROJECT_ID')
        or os.environ.get('FLASK_ENV') == 'production'
    )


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

def _config_si_absente(app, key, value):
    """Applique une valeur seulement si Config ne la définit pas déjà"""
    if not hasattr(Config, key):
        app.config[key] = value


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    # ── Derrière le proxy Railway : bon schéma https / bon host ──
    if _est_production() or os.environ.get('TRUST_PROXY') == '1':
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    # ── Cookies de session ──
    _config_si_absente(app, 'SESSION_COOKIE_HTTPONLY', True)
    _config_si_absente(app, 'SESSION_COOKIE_SAMESITE', 'Lax')
    if _est_production():
        _config_si_absente(app, 'SESSION_COOKIE_SECURE', True)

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

    # ── Variables disponibles dans tous les templates ──
    @app.context_processor
    def inject_conf_vars():
        return {
            't': t,
            'current_lang': get_current_language(),
            'available_languages': get_available_languages(),
            'db_fallback': is_fallback,
        }

    # ── Timeout de session (école, admin, professeur) ──
    @app.before_request
    def check_session_timeout():
        if request.endpoint is None or request.endpoint in PUBLIC_ENDPOINTS:
            return

        user_type = session.get('user_type')
        last_raw  = session.get('last_activity')

        if last_raw:
            try:
                expire = datetime.utcnow() - datetime.fromisoformat(last_raw) \
                         > timedelta(minutes=SESSION_TIMEOUT_MINUTES)
            except ValueError:
                expire = True        # horodatage corrompu → on déconnecte

            if expire:
                # On garde le choix de langue pour la page de connexion
                keep = {k: session[k] for k in ('lang', 'langue', 'language', 'prof_lang')
                        if k in session}
                lang = keep.get('prof_lang') if user_type == 'professeur' \
                       else (keep.get('lang') or keep.get('langue') or keep.get('language'))
                session.clear()
                session.update(keep)

                flash(MSG_EXPIRE['ar' if lang in ('ar', 'arabic', 'arabe') else 'fr'], 'warning')

                if user_type == 'admin':
                    return redirect(url_for('auth.admin_login'))
                if user_type == 'professeur':
                    return redirect(url_for('professeurs.prof_login'))
                return redirect(url_for('auth.login'))

        if user_type in ('admin', 'ecole', 'professeur'):
            session['last_activity'] = datetime.utcnow().isoformat()
            session.modified = True

    # ── Création des tables manquantes ──
    # (n'ajoute JAMAIS de colonnes à une table existante → utiliser flask db / SQL)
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
    print("🚀 Application démarrée sur http://127.0.0.1:5000")
    app.run(debug=True)
