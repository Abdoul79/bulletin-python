"""
security.py
Durcissement global de l'application Flask (EduBulletin).

Couvre :
  - CSRF (Flask-WTF) + injection automatique du jeton dans tous les formulaires / fetch
  - Cookies de session sécurisés (HttpOnly, Secure, SameSite, __Host-)
  - Expiration de session (inactivité + durée max), anti-vol de session (empreinte UA),
    vérification périodique que l'école / le professeur est toujours actif
  - En-têtes de sécurité (CSP, HSTS, X-Frame-Options, nosniff, Referrer-Policy, Cache-Control...)
  - HTTPS forcé, ProxyFix (Railway), validation du Host
  - Rate limiting (brute force, spam, énumération)
  - Pages d'erreur génériques (aucune fuite de détails techniques)
  - Utilitaires : mot de passe, nettoyage de texte, échappement LIKE, upload d'image,
    hash de jetons, session propre à la connexion, journal de sécurité

Utilisation dans app.py :

    from security import init_security, apply_route_limits
    app = Flask(__name__)
    init_security(app)            # AVANT l'enregistrement des blueprints
    ... register_blueprint(...) ...
    apply_route_limits(app)       # APRÈS l'enregistrement des blueprints
"""
import hashlib
import html
import io
import logging
import os
import re
import secrets
from datetime import datetime, timedelta

from flask import (abort, current_app, flash, jsonify, redirect, request,
                   render_template_string, session, url_for)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import CSRFError, CSRFProtect, generate_csrf
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

# ─────────────────────────────────────────────
#  Journal de sécurité
# ─────────────────────────────────────────────
logger = logging.getLogger('security')
if not logger.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter('%(asctime)s [SECURITY] %(message)s'))
    logger.addHandler(_h)
logger.setLevel(logging.INFO)


def security_log(event, **details):
    """Trace un événement de sécurité (connexion échouée, session expirée...)."""
    try:
        ip = request.remote_addr
    except RuntimeError:
        ip = '-'
    extra = ' '.join(f'{k}={v!r}' for k, v in details.items())
    logger.info('%s ip=%s %s', event, ip, extra)


# ─────────────────────────────────────────────
#  Paramètres
# ─────────────────────────────────────────────
IDLE_TIMEOUT = timedelta(minutes=int(os.environ.get(
    'SESSION_TIMEOUT_MINUTES', os.environ.get('SESSION_IDLE_MINUTES', 60))))
ADMIN_IDLE_TIMEOUT = timedelta(minutes=int(os.environ.get('ADMIN_IDLE_MINUTES', 20)))
ABSOLUTE_LIFETIME = timedelta(hours=int(os.environ.get('SESSION_MAX_HOURS', 8)))
STATUS_RECHECK = timedelta(minutes=5)

csrf = CSRFProtect()

limiter = Limiter(
    key_func=get_remote_address,
    default_limits=["300 per minute", "3000 per hour"],
    storage_uri=os.environ.get('RATELIMIT_STORAGE_URI', 'memory://'),
    headers_enabled=True,
)


@limiter.request_filter
def _no_limit_on_static():
    return request.endpoint == 'static'


def is_production():
    return (os.environ.get('APP_ENV', '').lower() == 'production'
            or os.environ.get('FLASK_ENV', '').lower() == 'production'
            or bool(os.environ.get('RAILWAY_ENVIRONMENT'))
            or bool(os.environ.get('RAILWAY_PROJECT_ID'))
            or bool(os.environ.get('RAILWAY_PUBLIC_DOMAIN')))


# ─────────────────────────────────────────────
#  Content-Security-Policy
#  Les templates actuels utilisent des scripts / handlers inline : 'unsafe-inline'
#  est donc nécessaire pour l'instant. Tout le reste est verrouillé.
# ─────────────────────────────────────────────
def _supabase_origin():
    """Origine du stockage Supabase (photos des élèves), lue dans SUPABASE_URL."""
    from urllib.parse import urlparse
    p = urlparse(os.environ.get('SUPABASE_URL', '').strip())
    if p.scheme in ('http', 'https') and p.netloc:
        return f'{p.scheme}://{p.netloc}'
    return ''


def _build_csp(prod):
    cdn = "https://cdn.jsdelivr.net https://cdnjs.cloudflare.com"
    directives = [
        "default-src 'self'",
        f"script-src 'self' 'unsafe-inline' {cdn}",
        f"style-src 'self' 'unsafe-inline' https://fonts.googleapis.com {cdn}",
        f"font-src 'self' data: https://fonts.gstatic.com {cdn}",
        "img-src " + " ".join(filter(None, [
            "'self'", "data:", "blob:",
            _supabase_origin(),            # photos stockées sur Supabase Storage
            "https://*.supabase.co",
        ])),
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
    if prod:
        directives.append("upgrade-insecure-requests")
    return '; '.join(directives)


# ─────────────────────────────────────────────
#  Pages d'erreur génériques
# ─────────────────────────────────────────────
_ERRORS = {
    400: ("Requête invalide", "La requête n'a pas pu être traitée. Rechargez la page et réessayez."),
    403: ("Accès refusé", "Vous n'avez pas l'autorisation d'accéder à cette ressource."),
    404: ("Page introuvable", "La page demandée n'existe pas."),
    405: ("Méthode non autorisée", "Cette action n'est pas autorisée."),
    413: ("Fichier trop volumineux", "Le fichier envoyé dépasse la taille autorisée."),
    429: ("Trop de tentatives", "Vous avez effectué trop de requêtes. Patientez quelques instants avant de réessayer."),
    500: ("Erreur interne", "Une erreur est survenue. Réessayez dans un instant."),
}

_ERR_TPL = """<!DOCTYPE html><html lang="fr"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{{ code }} — EduBulletin</title>
<style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#f5f0e8;font-family:Arial,sans-serif;color:#0d1117;padding:20px}
.box{background:#fff;border:1px solid #e8edf2;border-radius:20px;padding:40px;max-width:440px;text-align:center}
h1{font-size:3rem;margin:0;color:#c9a84c}h2{margin:8px 0}p{color:#6b7685;line-height:1.6}
a{display:inline-block;margin-top:16px;background:#0d1117;color:#c9a84c;padding:10px 22px;border-radius:10px;text-decoration:none;font-weight:700}</style>
</head><body><div class="box"><h1>{{ code }}</h1><h2>{{ title }}</h2><p>{{ message }}</p>
<a href="{{ home }}">Retour à l'accueil</a></div></body></html>"""


def _wants_json():
    return (request.is_json
            or request.path.startswith('/api/')
            or 'application/json' in (request.headers.get('Accept') or '')
            or request.headers.get('X-Requested-With') == 'XMLHttpRequest')


def _error_response(code, message=None):
    title, default_msg = _ERRORS.get(code, _ERRORS[500])
    message = message or default_msg
    if _wants_json():
        return jsonify({'success': False, 'message': message}), code
    try:
        home = url_for('auth.index')
    except Exception:
        home = '/'
    return render_template_string(_ERR_TPL, code=code, title=title,
                                  message=message, home=home), code


# ─────────────────────────────────────────────
#  Gardien de session
# ─────────────────────────────────────────────
_KEEP_KEYS = ('lang', 'langue', 'language', 'prof_lang')
_MSG_EXPIRE = {
    'fr': "⏰ Votre session a expiré. Veuillez vous reconnecter.",
    'ar': "⏰ انتهت صلاحية الجلسة. يرجى تسجيل الدخول من جديد.",
}


def _force_logout(reason):
    kind = session.get('user_type')
    is_prof = 'professeur_id' in session
    # On garde le choix de langue pour la page de connexion
    keep = {k: session[k] for k in _KEEP_KEYS if k in session}
    lang = keep.get('prof_lang') if is_prof else (
        keep.get('lang') or keep.get('langue') or keep.get('language'))
    security_log('session_terminee', raison=reason, type=kind)
    session.clear()
    session.update(keep)
    flash(_MSG_EXPIRE['ar' if lang in ('ar', 'arabic', 'arabe') else 'fr'], 'warning')
    if kind == 'admin':
        return redirect(url_for('auth.admin_login'))
    if is_prof:
        return redirect(url_for('professeurs.prof_login'))
    return redirect(url_for('auth.login'))


def _session_guard():
    if not any(k in session for k in ('ecole_id', 'professeur_id', 'admin_logged_in')):
        return None

    now = datetime.utcnow()

    # 1) Empreinte du navigateur : un cookie volé et rejoué ailleurs est rejeté
    ua = hashlib.sha256((request.headers.get('User-Agent') or '').encode()).hexdigest()[:20]
    if session.get('_ua') and session['_ua'] != ua:
        return _force_logout('empreinte_navigateur')
    session['_ua'] = ua

    # 2) Durée de vie absolue
    started = session.get('_start')
    if started:
        try:
            if now - datetime.fromisoformat(started) > ABSOLUTE_LIFETIME:
                return _force_logout('duree_max')
        except ValueError:
            return _force_logout('start_invalide')
    else:
        session['_start'] = now.isoformat()

    # 3) Inactivité
    limit = ADMIN_IDLE_TIMEOUT if session.get('user_type') == 'admin' else IDLE_TIMEOUT
    last = session.get('last_activity')
    if last:
        try:
            if now - datetime.fromisoformat(last) > limit:
                return _force_logout('inactivite')
        except ValueError:
            return _force_logout('activite_invalide')
    session['last_activity'] = now.isoformat()
    session.permanent = True

    # 4) Le compte est-il toujours actif ? (école suspendue / supprimée, prof désactivé)
    checked = session.get('_chk')
    due = True
    if checked:
        try:
            due = now - datetime.fromisoformat(checked) > STATUS_RECHECK
        except ValueError:
            due = True
    if due:
        from models import db, Ecole, Professeur
        if 'ecole_id' in session:
            ecole = db.session.get(Ecole, session['ecole_id'])
            if not ecole or getattr(ecole, 'statut', 'actif') != 'actif':
                return _force_logout('ecole_inactive')
        if 'professeur_id' in session:
            prof = db.session.get(Professeur, session['professeur_id'])
            if not prof or not prof.actif:
                return _force_logout('prof_inactif')
        session['_chk'] = now.isoformat()
    return None


# ─────────────────────────────────────────────
#  Initialisation
# ─────────────────────────────────────────────
_WEAK_MARKERS = ('change', 'fallback', 'dev_secret', 'dev-secret', 'your-secret',
                 'secret-key', 'secret_key', 'supersecret', 'password', 'example')


def _is_weak_secret(secret):
    s = str(secret or '').lower()
    return len(s) < 32 or s in ('dev', 'secret') or any(m in s for m in _WEAK_MARKERS)


def init_security(app, public_endpoints=()):
    """public_endpoints : endpoints accessibles sans contrôle de session
    (pages de connexion, vérification publique des bulletins, fichiers statiques...)."""
    prod = is_production()
    public_endpoints = set(public_endpoints)

    # ── Clé secrète : variable FLASK_SECRET_KEY uniquement ──
    # (on ne lit volontairement pas SECRET_KEY, qui peut contenir une clé Supabase)
    secret = os.environ.get('FLASK_SECRET_KEY')
    if _is_weak_secret(secret):
        if prod:
            raise RuntimeError("FLASK_SECRET_KEY absente, trop courte (32 caractères minimum) ou par défaut : "
                               "définissez une vraie clé dans les variables d'environnement.")
        # En local : clé aléatoire temporaire (jamais une clé connue de tous)
        secret = secrets.token_hex(32)
        logger.warning("FLASK_SECRET_KEY absente ou faible : clé temporaire utilisée "
                       "(les sessions sont perdues à chaque redémarrage).")

    app.config.update(
        SECRET_KEY=secret,
        # Cookies
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=prod,
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_NAME='__Host-session' if prod else 'session',
        PERMANENT_SESSION_LIFETIME=ABSOLUTE_LIFETIME,
        PREFERRED_URL_SCHEME='https' if prod else 'http',
        # CSRF
        WTF_CSRF_TIME_LIMIT=60 * 60 * 8,
        WTF_CSRF_SSL_STRICT=prod,
        # Uploads / requêtes
        MAX_CONTENT_LENGTH=8 * 1024 * 1024,
        JSON_SORT_KEYS=False,
    )

    if prod:
        app.debug = False
        app.config['TESTING'] = False
    if prod or os.environ.get('TRUST_PROXY') == '1':
        # Railway / proxy : fait confiance à UN seul niveau de proxy
        # (ne pas appliquer ProxyFix ailleurs : il ne doit l'être qu'une fois)
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    csrf.init_app(app)
    limiter.init_app(app)
    csp = _build_csp(prod)

    allowed_hosts = {h.strip().lower() for h in os.environ.get('ALLOWED_HOSTS', '').split(',') if h.strip()}

    # ── Avant chaque requête ──
    @app.before_request
    def _guard():
        if request.endpoint == 'static' or request.path == '/health':
            return None
        if prod and not request.is_secure:
            if request.method in ('GET', 'HEAD'):
                return redirect(request.url.replace('http://', 'https://', 1), code=301)
            abort(400)
        if allowed_hosts and request.host.split(':')[0].lower() not in allowed_hosts:
            security_log('host_refuse', host=request.host)
            abort(400)
        if request.endpoint is None or request.endpoint in public_endpoints:
            return None
        return _session_guard()

    # ── Après chaque réponse ──
    @app.after_request
    def _headers(resp):
        h = resp.headers
        h['X-Content-Type-Options'] = 'nosniff'
        h['X-Frame-Options'] = 'DENY'
        h['Content-Security-Policy'] = csp
        h['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=(), payment=(), usb=()'
        h['Cross-Origin-Opener-Policy'] = 'same-origin'
        h['Cross-Origin-Resource-Policy'] = 'same-origin'
        h['X-Permitted-Cross-Domain-Policies'] = 'none'
        # Le jeton de réinitialisation est dans l'URL : ne jamais le laisser fuiter via Referer
        if request.path.startswith('/reinitialiser-mot-de-passe/'):
            h['Referrer-Policy'] = 'same-origin'
        else:
            h['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        if prod:
            h['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'
        if request.endpoint != 'static':
            authed = any(k in session for k in ('ecole_id', 'professeur_id', 'admin_logged_in'))
            if authed or request.path.startswith('/reinitialiser-mot-de-passe/'):
                h['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
                h['Pragma'] = 'no-cache'

        # Injection automatique du jeton CSRF dans toutes les pages HTML
        # (aucune modification des templates nécessaire)
        if (resp.status_code == 200 and resp.mimetype == 'text/html'
                and not resp.direct_passthrough):
            body = resp.get_data(as_text=True)
            if '</head>' in body and 'name="csrf-token"' not in body:
                tag = ('<meta name="csrf-token" content="%s">'
                       '<script src="%s"></script>') % (
                           generate_csrf(), url_for('static', filename='js/csrf.js'))
                resp.set_data(body.replace('</head>', tag + '</head>', 1))
        return resp

    # ── Erreurs ──
    @app.errorhandler(CSRFError)
    def _csrf_error(e):
        security_log('csrf_refuse', raison=e.description, chemin=request.path)
        return _error_response(400, "Votre session a expiré. Rechargez la page puis réessayez.")

    for code in (400, 403, 404, 405, 413, 429):
        app.register_error_handler(code, lambda e, c=code: _error_response(c))

    @app.errorhandler(500)
    def _server_error(e):
        try:
            from models import db
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.exception("Erreur 500")
        return _error_response(500)

    return app


# ─────────────────────────────────────────────
#  Limites par route (à appeler APRÈS register_blueprint)
# ─────────────────────────────────────────────
def _login_key():
    email = (request.form.get('email') or '').strip().lower()
    return f'{get_remote_address()}|{email}'


def apply_route_limits(app):
    ip = get_remote_address
    rules = [
        # endpoint,                         limite,                      clé,        méthodes, portée
        ('auth.login',                      '5 per minute;20 per hour',  _login_key, ['POST'], 'login_compte'),
        ('auth.login',                      '30 per hour',               ip,         ['POST'], 'login_ip'),
        ('auth.admin_login',                '3 per minute;10 per hour',  ip,         ['POST'], 'admin_login'),
        ('professeurs.prof_login',          '5 per minute;20 per hour',  _login_key, ['POST'], 'prof_login'),
        ('auth.ecole_register',             '5 per hour',                ip,         ['POST'], 'inscription'),
        ('auth.mot_de_passe_oublie',        '5 per hour',                ip,         ['POST'], 'mdp_oublie'),
        ('auth.reinitialiser_mot_de_passe', '10 per hour',               ip,         ['POST'], 'mdp_reset'),
        ('main.changer_mot_de_passe',       '10 per hour',               ip,         ['POST'], 'mdp_change'),
        ('main.changer_mot_de_passe_ar',    '10 per hour',               ip,         ['POST'], 'mdp_change_ar'),
        ('verification.verifier_bulletin',  '30 per minute',             ip,         None,     'verif_bulletin'),
        ('search.global_search',            '60 per minute',             ip,         None,     'recherche'),
        ('search.search_suggestions',       '120 per minute',            ip,         None,     'suggestions'),
    ]
    for endpoint, limit, key, methods, scope in rules:
        view = app.view_functions.get(endpoint)
        if view is None:
            logger.warning("Limite ignorée : endpoint introuvable (%s)", endpoint)
            continue
        view = limiter.limit(limit, key_func=key, methods=methods, scope=scope)(view)
        app.view_functions[endpoint] = view


# ─────────────────────────────────────────────
#  Utilitaires
# ─────────────────────────────────────────────
_DUMMY_HASH = generate_password_hash('mot-de-passe-factice-anti-timing')
_COMMON_PASSWORDS = {
    '12345678', '123456789', '1234567890', 'password', 'password1', 'motdepasse',
    'azertyuiop', 'azerty123', 'qwertyuiop', 'qwerty123', 'iloveyou', '00000000',
    '11111111', 'admin123', 'abc12345', 'edubulletin', 'school123', 'ecole123',
}


def check_password_safe(stored_hash, password):
    """Vérifie un mot de passe en temps constant, même si le compte n'existe pas
    (empêche de deviner quels e-mails sont enregistrés par le temps de réponse)."""
    if not stored_hash:
        check_password_hash(_DUMMY_HASH, password or '')
        return False
    return check_password_hash(stored_hash, password or '')


def valider_mot_de_passe(password, email=None):
    """Retourne la liste des erreurs (vide = mot de passe accepté)."""
    erreurs = []
    pw = password or ''
    if len(pw) < 8:
        erreurs.append("Le mot de passe doit contenir au moins 8 caractères.")
    if len(pw) > 128:
        erreurs.append("Le mot de passe est trop long (128 caractères maximum).")
    if not re.search(r'[A-Za-z]', pw) or not re.search(r'\d', pw):
        erreurs.append("Le mot de passe doit contenir au moins une lettre et un chiffre.")
    if pw.lower() in _COMMON_PASSWORDS:
        erreurs.append("Ce mot de passe est trop courant. Choisissez-en un autre.")
    if email and pw.lower() == email.lower():
        erreurs.append("Le mot de passe ne doit pas être identique à l'e-mail.")
    return erreurs


_CONTROL_CHARS = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


def clean_text(value, max_len=150):
    """Nettoie une saisie texte : espaces, caractères de contrôle, longueur maximale."""
    if value is None:
        return ''
    value = _CONTROL_CHARS.sub('', str(value)).strip()
    return value[:max_len]


def like_escape(value):
    """Échappe % et _ pour un LIKE/ILIKE : à utiliser avec escape='\\\\'.
        Eleve.nom.ilike(f'%{like_escape(q)}%', escape='\\\\')"""
    return value.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def safe_next_url(target, fallback='/'):
    """Accepte uniquement un chemin relatif interne (anti open-redirect)."""
    if not target or not target.startswith('/') or target.startswith('//') or '\\' in target:
        return fallback
    return target


def hash_token(token):
    """Les jetons (réinitialisation de mot de passe...) sont stockés hachés en base :
    une fuite de la base ne donne pas de lien valide."""
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def start_session(**data):
    """À appeler à la connexion : repart d'une session vide (anti session fixation)."""
    session.clear()
    session.permanent = True
    session.update(data)
    now = datetime.utcnow().isoformat()
    session['last_activity'] = now
    session['_start'] = now
    session['_sid'] = secrets.token_hex(8)


_LOGO_EXT = {'png', 'jpg', 'jpeg', 'webp'}


def sauvegarder_logo(file, dossier='static/img'):
    """Valide et enregistre un logo. Retourne le nom du fichier (ou None si aucun fichier).
    Lève ValueError avec un message affichable si le fichier est refusé.
    - extension et contenu réel vérifiés (Pillow), SVG refusé (vecteur XSS)
    - ré-encodage en PNG : supprime métadonnées et contenus cachés
    - nom aléatoire : aucune écrasement ni traversée de chemin"""
    if not file or not file.filename:
        return None
    ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else ''
    if ext not in _LOGO_EXT:
        raise ValueError("Format de logo refusé (PNG, JPG ou WEBP uniquement).")
    try:
        from PIL import Image
        img = Image.open(file.stream)
        img.verify()
        file.stream.seek(0)
        img = Image.open(file.stream)
        if img.format not in ('PNG', 'JPEG', 'WEBP'):
            raise ValueError
        if img.width * img.height > 25_000_000:
            raise ValueError
        img = img.convert('RGBA' if img.mode in ('RGBA', 'LA', 'P') else 'RGB')
        img.thumbnail((600, 600))
    except Exception:
        raise ValueError("Le fichier n'est pas une image valide.")
    nom = f'logo_{secrets.token_hex(16)}.png'
    os.makedirs(dossier, exist_ok=True)
    img.save(os.path.join(dossier, nom), 'PNG')
    return nom


def preparer_image(file, max_px=800, qualite=85):
    """Valide une photo envoyée par un utilisateur et la ré-encode en JPEG.
    Retourne les octets du JPEG, ou None si aucun fichier n'a été envoyé.
    Lève ValueError si le fichier est refusé.
    - extension et contenu réel vérifiés (Pillow) ; SVG et autres formats refusés
    - ré-encodage : les métadonnées EXIF (position GPS, appareil...) et tout contenu
      caché sont supprimés. Important pour les photos d'enfants.
    - taille limitée (max_px) pour alléger le stockage"""
    if not file or not file.filename:
        return None
    ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else ''
    if ext not in _LOGO_EXT:
        raise ValueError("Format refusé (JPG, PNG ou WEBP uniquement).")
    try:
        from PIL import Image, ImageOps
        img = Image.open(file.stream)
        img.verify()
        file.stream.seek(0)
        img = Image.open(file.stream)
        if img.format not in ('PNG', 'JPEG', 'WEBP'):
            raise ValueError
        if img.width * img.height > 25_000_000:
            raise ValueError
        img = ImageOps.exif_transpose(img)      # garde la bonne orientation avant de purger l'EXIF
        if img.mode in ('RGBA', 'LA', 'P'):
            img = img.convert('RGBA')
            fond = Image.new('RGB', img.size, (255, 255, 255))
            fond.paste(img, mask=img.split()[-1])
            img = fond
        else:
            img = img.convert('RGB')
        img.thumbnail((max_px, max_px))
        buf = io.BytesIO()
        img.save(buf, 'JPEG', quality=qualite, optimize=True)
        return buf.getvalue()
    except Exception:
        raise ValueError("Le fichier n'est pas une image valide.")
