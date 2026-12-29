"""
models.py — modèles SQLAlchemy (EduBulletin)

Les longueurs de colonnes correspondent aux limites appliquées dans les routes
(clean_text) : un texte accepté par le formulaire ne peut plus faire échouer
l'enregistrement en base. Voir migration_securite.sql pour appliquer ces
changements à la base existante (create_all() ne modifie jamais une table existante).
"""
import uuid
from datetime import datetime

from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()
migrate = Migrate()


# ═══════════════════════════════════════════════════════
#  ÉCOLE
# ═══════════════════════════════════════════════════════

class Ecole(db.Model):
    __tablename__ = 'ecole'

    id           = db.Column(db.Integer, primary_key=True)
    nom          = db.Column(db.String(150), nullable=False)
    email        = db.Column(db.String(254), unique=True, nullable=False)
    mot_de_passe = db.Column(db.String(255), nullable=False)      # hash werkzeug (jamais le mot de passe)
    directeur    = db.Column(db.String(150))
    adresse      = db.Column(db.Text)
    telephone    = db.Column(db.String(30))
    logo         = db.Column(db.String(100))
    statut       = db.Column(db.String(20), default='actif')      # actif | suspendu | en_attente
    type_ecole   = db.Column(db.String(20), default='francaise')
    is_active        = db.Column(db.Boolean, default=False, nullable=False)
    date_inscription = db.Column(db.DateTime, nullable=True)
    coefficients_actifs = db.Column(db.Boolean, default=False, nullable=False)  # si True, on utilise les coefficients de Creneau ; sinon, coeff=1 par défaut
    version_pro = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())  # activée par l'admin (voir pro.py)

    classes             = db.relationship('Classe',        backref='ecole', lazy=True, cascade='all, delete-orphan')
    matricules_utilises = db.relationship('MatriculeUsed', backref='ecole', lazy=True, cascade='all, delete-orphan')


# ═══════════════════════════════════════════════════════
#  PROFESSEURS
# ═══════════════════════════════════════════════════════

class Professeur(db.Model):
    """Compte professeur lié à une école"""
    __tablename__ = 'professeur'

    id            = db.Column(db.Integer, primary_key=True)
    ecole_id      = db.Column(db.Integer, db.ForeignKey('ecole.id'), nullable=False, index=True)
    nom           = db.Column(db.String(100), nullable=False)
    prenom        = db.Column(db.String(100), nullable=False)
    email         = db.Column(db.String(254), unique=True, nullable=False)
    mot_de_passe  = db.Column(db.String(255), nullable=False)     # hash werkzeug
    telephone     = db.Column(db.String(30), nullable=True)
    actif         = db.Column(db.Boolean, default=True)
    date_creation = db.Column(db.DateTime, default=datetime.utcnow)
    doit_changer_mdp = db.Column(db.Boolean, nullable=False, default=True, server_default=db.false())

    ecole        = db.relationship('Ecole', backref=db.backref('professeurs', lazy=True))
    affectations = db.relationship('ProfesseurAffectation', backref='professeur', lazy=True,
                                   cascade='all, delete-orphan')

    @property
    def nom_complet(self):
        return f"{self.prenom} {self.nom}"

    def __repr__(self):
        return f'<Professeur {self.nom_complet}>'


class ProfesseurAffectation(db.Model):
    """
    Affectation d'un professeur à une matière dans une classe.
    Un prof peut avoir plusieurs paires (classe, matière).
    """
    __tablename__ = 'professeur_affectation'

    id            = db.Column(db.Integer, primary_key=True)
    professeur_id = db.Column(db.Integer, db.ForeignKey('professeur.id'), nullable=False, index=True)
    classe_id     = db.Column(db.Integer, db.ForeignKey('classe.id'),     nullable=False, index=True)
    matiere_id    = db.Column(db.Integer, db.ForeignKey('matiere.id'),    nullable=False, index=True)
    

    classe  = db.relationship('Classe',  backref=db.backref('affectations', lazy=True))
    matiere = db.relationship('Matiere', backref=db.backref('affectations', lazy=True, passive_deletes=True))

    __table_args__ = (
        db.UniqueConstraint('professeur_id', 'classe_id', 'matiere_id', name='uq_prof_classe_matiere'),
    )

    def __repr__(self):
        return f'<Affectation prof={self.professeur_id} classe={self.classe_id} mat={self.matiere_id}>'


# ═══════════════════════════════════════════════════════
#  CLASSES
# ═══════════════════════════════════════════════════════

class Classe(db.Model):
    __tablename__ = 'classe'

    id             = db.Column(db.Integer, primary_key=True)
    nom            = db.Column(db.String(50), nullable=False)
    ecole_id       = db.Column(db.Integer, db.ForeignKey('ecole.id'), nullable=False, index=True)
    annee_scolaire = db.Column(db.String(9), default='2025-2026')

    eleves = db.relationship('Eleve', backref='classe', lazy=True, cascade='all, delete-orphan')
    # NB : plus de relation « matieres ». Une matière appartient à l'ÉCOLE (catalogue) ;
    # une classe y est reliée par ses créneaux (Classe.creneaux, voir Creneau).
    # Dans la classe Ecole
    



# ═══════════════════════════════════════════════════════
#  MATIÈRES (catalogue de l'école) + CRÉNEAUX (emploi du temps d'une classe)
# ═══════════════════════════════════════════════════════

class Matiere(db.Model):
    __tablename__ = 'matiere'

    id       = db.Column(db.Integer, primary_key=True)
    nom      = db.Column(db.String(100), nullable=False)
    ecole_id = db.Column(db.Integer, db.ForeignKey('ecole.id'), nullable=True, index=True)

    # ── ANCIENNES colonnes (avant le catalogue) : inutilisées, vidées par la migration.
    #    À supprimer du modèle ET de la base quand tout est vérifié (voir migration_securite.sql, étape 3).
    professeur = db.Column(db.String(100), nullable=True)
    jour       = db.Column(db.String(20),  nullable=True)
    heure      = db.Column(db.Time,        nullable=True)
    duree      = db.Column(db.Integer, default=1)
    classe_id  = db.Column(db.Integer, db.ForeignKey('classe.id'), nullable=True)

    notes    = db.relationship('Note',     backref='matiere', lazy=True, cascade='all, delete-orphan')
    creneaux = db.relationship('Creneau', backref='matiere', lazy=True, cascade='all, delete-orphan')

    __table_args__ = (
        db.UniqueConstraint('ecole_id', 'nom', name='uq_matiere_ecole_nom'),
    )

    def __repr__(self):
        return f'<Matiere {self.nom}>'


class Creneau(db.Model):
    """Une séance de l'emploi du temps d'une classe (matière + professeur + jour/heure)."""
    __tablename__ = 'creneau'

    id         = db.Column(db.Integer, primary_key=True)
    classe_id  = db.Column(db.Integer, db.ForeignKey('classe.id'),  nullable=False, index=True)
    matiere_id = db.Column(db.Integer, db.ForeignKey('matiere.id'), nullable=False, index=True)
    professeur = db.Column(db.String(100), nullable=True)
    jour       = db.Column(db.String(20),  nullable=True)
    heure      = db.Column(db.Time,        nullable=True)
    duree      = db.Column(db.Float, default=1)    # Float : le formulaire envoie 1.5, 2.5
    # Dans la classe Creneau
    coefficient = db.Column(db.Float, nullable=False, default=1.0)


    classe = db.relationship('Classe', backref=db.backref('creneaux', lazy=True, cascade='all, delete-orphan'))

    __table_args__ = (
        db.Index('ix_creneau_classe_jour', 'classe_id', 'jour'),
    )


# ═══════════════════════════════════════════════════════
#  ABSENCES
# ═══════════════════════════════════════════════════════

class Absence(db.Model):
    """Enregistrement des absences par demi-journée"""
    __tablename__ = 'absence'

    id           = db.Column(db.Integer, primary_key=True)
    eleve_id     = db.Column(db.Integer, db.ForeignKey('eleve.id'),  nullable=False, index=True)
    classe_id    = db.Column(db.Integer, db.ForeignKey('classe.id'), nullable=False)
    date_absence = db.Column(db.Date, nullable=False)
    matin        = db.Column(db.Boolean, default=False)   # avant midi
    apres_midi   = db.Column(db.Boolean, default=False)   # après midi
    justifiee    = db.Column(db.Boolean, default=False)
    motif        = db.Column(db.String(200), nullable=True)

    eleve  = db.relationship('Eleve',  backref=db.backref('absences',    lazy=True))
    classe = db.relationship('Classe', backref=db.backref('absences_cl', lazy=True))

    __table_args__ = (
        db.Index('ix_absence_classe_date', 'classe_id', 'date_absence'),
    )

    @property
    def journee_entiere(self):
        return self.matin and self.apres_midi

    @property
    def nb_demi_journees(self):
        return int(self.matin) + int(self.apres_midi)

    def __repr__(self):
        return f'<Absence eleve={self.eleve_id} date={self.date_absence}>'


# ═══════════════════════════════════════════════════════
#  ÉLÈVES
# ═══════════════════════════════════════════════════════

class Eleve(db.Model):
    __tablename__ = 'eleve'

    id               = db.Column(db.Integer, primary_key=True)
    matricule        = db.Column(db.String(20), nullable=False)   # unique par école (voir MatriculeUsed)
    prenom           = db.Column(db.String(100), nullable=False)
    nom              = db.Column(db.String(100), nullable=False)
    date_naissance   = db.Column(db.Date)
    sexe             = db.Column(db.String(1))
    classe_id        = db.Column(db.Integer, db.ForeignKey('classe.id'), nullable=False, index=True)
    tuteur           = db.Column(db.String(150))
    telephone_tuteur = db.Column(db.String(30))
    date_enregistrement = db.Column(db.DateTime, default=datetime.utcnow)
    photo_url     = db.Column(db.String(255), nullable=True)
    archive       = db.Column(db.Boolean, default=False, nullable=False)
    date_archive  = db.Column(db.DateTime, nullable=True)
    motif_archive = db.Column(db.String(300), nullable=True)

    notes      = db.relationship('Note',      backref='eleve', lazy=True, cascade='all, delete-orphan')
    scolarites = db.relationship('Scolarite', back_populates='eleve', cascade='all, delete-orphan')

    def __repr__(self):
        return f'<Eleve {self.matricule} - {self.prenom} {self.nom}>'


# ═══════════════════════════════════════════════════════
#  SCOLARITÉ / PAIEMENTS
# ═══════════════════════════════════════════════════════

class Scolarite(db.Model):
    """Frais de scolarité annuels d'un élève"""
    __tablename__ = 'scolarite'

    id             = db.Column(db.Integer, primary_key=True)
    eleve_id       = db.Column(db.Integer, db.ForeignKey('eleve.id', ondelete='CASCADE'),
                               nullable=False, index=True)
    classe_id      = db.Column(db.Integer, db.ForeignKey('classe.id'), nullable=False)
    montant_total  = db.Column(db.Float, nullable=False, default=0.0)   # montant annuel total
    annee_scolaire = db.Column(db.String(20), nullable=False)
    date_creation  = db.Column(db.DateTime, default=datetime.utcnow)

    eleve     = db.relationship('Eleve', back_populates='scolarites')
    classe    = db.relationship('Classe', backref='scolarites', lazy=True)
    paiements = db.relationship('Paiement', backref='scolarite', lazy=True,
                                cascade='all, delete-orphan')

    __table_args__ = (
        db.CheckConstraint('montant_total >= 0', name='ck_scolarite_total_positif'),
        db.UniqueConstraint('eleve_id', 'annee_scolaire', name='uq_scolarite_eleve_annee'),
    )

    @property
    def montant_paye(self):
        return sum(p.montant for p in self.paiements)

    @property
    def montant_restant(self):
        return max(0.0, self.montant_total - self.montant_paye)

    @property
    def est_solde(self):
        return self.montant_restant <= 0

    @property
    def pourcentage_paye(self):
        if self.montant_total == 0:
            return 100
        return min(100, int(self.montant_paye / self.montant_total * 100))

    def __repr__(self):
        return f'<Scolarite eleve={self.eleve_id} total={self.montant_total}>'


class Paiement(db.Model):
    """Un versement effectué pour une scolarité"""
    __tablename__ = 'paiement'

    id            = db.Column(db.Integer, primary_key=True)
    scolarite_id  = db.Column(db.Integer, db.ForeignKey('scolarite.id'), nullable=False, index=True)
    montant       = db.Column(db.Float, nullable=False)
    date_paiement = db.Column(db.DateTime, default=datetime.utcnow)
    numero_recu   = db.Column(db.String(50), unique=True, nullable=False)
    mode_paiement = db.Column(db.String(30), default='espèces')    # espèces, mobile money, virement
    notes         = db.Column(db.String(500), nullable=True)
    encaisseur    = db.Column(db.String(100), nullable=True)       # nom du caissier

    __table_args__ = (
        db.CheckConstraint('montant > 0', name='ck_paiement_montant_positif'),
    )

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if not self.numero_recu:
            self.numero_recu = self._generer_numero()

    @staticmethod
    def _generer_numero():
        """Génère un numéro de reçu unique : REC-YYYYMMDD-XXXXXX"""
        date_str = datetime.utcnow().strftime('%Y%m%d')
        uid = uuid.uuid4().hex[:6].upper()
        return f'REC-{date_str}-{uid}'

    def __repr__(self):
        return f'<Paiement {self.numero_recu} {self.montant}>'


# ═══════════════════════════════════════════════════════
#  MATRICULES
# ═══════════════════════════════════════════════════════

class MatriculeUsed(db.Model):
    """Historique des matricules par école — jamais réattribués au sein d'un même établissement."""
    __tablename__ = 'matricule_used'
    __table_args__ = (
        db.UniqueConstraint('matricule', 'ecole_id', name='uq_matricule_ecole'),
    )

    id        = db.Column(db.Integer, primary_key=True)
    matricule = db.Column(db.String(20), nullable=False)
    ecole_id  = db.Column(db.Integer, db.ForeignKey('ecole.id'), nullable=False)
    used_at   = db.Column(db.DateTime, default=datetime.utcnow)


# ═══════════════════════════════════════════════════════
#  NOTES
# ═══════════════════════════════════════════════════════

class Note(db.Model):
    __tablename__ = 'note'

    id          = db.Column(db.Integer, primary_key=True)
    eleve_id    = db.Column(db.Integer, db.ForeignKey('eleve.id'),   nullable=False, index=True)
    matiere_id  = db.Column(db.Integer, db.ForeignKey('matiere.id'), nullable=False, index=True)
    note        = db.Column(db.Float, nullable=False)
    trimestre   = db.Column(db.String(2), nullable=False)          # T1 | T2 | T3
    statut      = db.Column(db.String(10), default='active')       # active | suspendue
    date_saisie = db.Column(db.DateTime, default=datetime.utcnow)
    professeur_id = db.Column(db.Integer, db.ForeignKey('professeur.id'), nullable=True)
    professeur    = db.relationship('Professeur', backref=db.backref('notes_saisies', lazy=True))

    __table_args__ = (
        db.CheckConstraint('note >= 0 AND note <= 20', name='ck_note_entre_0_et_20'),
        db.CheckConstraint("trimestre IN ('T1', 'T2', 'T3')", name='ck_note_trimestre'),
    )

    def __repr__(self):
        return f'<Note {self.note} - Élève:{self.eleve_id} Matière:{self.matiere_id}>'


# ═══════════════════════════════════════════════════════
#  PARAMÈTRES GLOBAUX
# ═══════════════════════════════════════════════════════

class Config(db.Model):
    """Table clé-valeur pour les paramètres globaux de l'application."""
    __tablename__ = 'config'

    id     = db.Column(db.Integer, primary_key=True)
    cle    = db.Column(db.String(100), unique=True, nullable=False)   # ex : 'whatsapp_number'
    valeur = db.Column(db.String(255), nullable=True)

    @staticmethod
    def get(cle, default=None):
        row = Config.query.filter_by(cle=cle).first()
        return row.valeur if row else default

    @staticmethod
    def set(cle, valeur):
        row = Config.query.filter_by(cle=cle).first()
        if row:
            row.valeur = valeur
        else:
            row = Config(cle=cle, valeur=valeur)
            db.session.add(row)
        db.session.commit()


# ═══════════════════════════════════════════════════════
#  VÉRIFICATION DES BULLETINS (QR code) / RÉINITIALISATION DE MOT DE PASSE
# ═══════════════════════════════════════════════════════

class BulletinVerification(db.Model):
    """Code unique de vérification d'un bulletin"""
    __tablename__ = 'bulletin_verification'

    id             = db.Column(db.Integer, primary_key=True)
    code           = db.Column(db.String(64), unique=True, nullable=False, index=True)
    eleve_id       = db.Column(db.Integer, db.ForeignKey('eleve.id'),  nullable=False)
    classe_id      = db.Column(db.Integer, db.ForeignKey('classe.id'), nullable=False)
    annee_scolaire = db.Column(db.String(20), nullable=False)
    date_creation  = db.Column(db.DateTime, default=datetime.utcnow)
    nb_scans       = db.Column(db.Integer, default=0)
    dernier_scan   = db.Column(db.DateTime, nullable=True)

    eleve  = db.relationship('Eleve',  backref=db.backref('verifications', lazy=True))
    classe = db.relationship('Classe', backref=db.backref('verifications', lazy=True))

    @staticmethod
    def generer_ou_obtenir(eleve_id, classe_id, annee_scolaire):
        """Retourne le code existant ou en crée un nouveau (uuid4 : 128 bits aléatoires)"""
        verif = BulletinVerification.query.filter_by(
            eleve_id=eleve_id,
            classe_id=classe_id,
            annee_scolaire=annee_scolaire
        ).first()
        if not verif:
            verif = BulletinVerification(
                code=uuid.uuid4().hex,
                eleve_id=eleve_id,
                classe_id=classe_id,
                annee_scolaire=annee_scolaire
            )
            db.session.add(verif)
            db.session.commit()
        return verif

    def __repr__(self):
        return f'<BulletinVerification {self.code[:8]}...>'


class LoginAttempt(db.Model):
    """Échecs de connexion par adresse IP (blocage d'1h après 3 échecs)."""
    __tablename__ = 'login_attempt'

    id = db.Column(db.Integer, primary_key=True)
    ip = db.Column(db.String(64), nullable=False, unique=True, index=True)
    echecs = db.Column(db.Integer, nullable=False, default=0)
    derniere_tentative = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    bloque_jusqua = db.Column(db.DateTime, nullable=True)


class ConnexionLog(db.Model):
    """Journal des tentatives de connexion (école, professeur, admin). Conservé 30 jours."""
    __tablename__ = 'connexion_log'

    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)
    ip = db.Column(db.String(64), nullable=False, index=True)
    role = db.Column(db.String(10), nullable=False)       # 'ecole' | 'prof' | 'admin'
    email = db.Column(db.String(254), nullable=False, default='')
    resultat = db.Column(db.String(10), nullable=False)   # 'ok' | 'echec' | 'bloque'


class IpBannie(db.Model):
    """IP bannies manuellement par l'administrateur (tout le site leur est refusé)."""
    __tablename__ = 'ip_bannie'

    id = db.Column(db.Integer, primary_key=True)
    ip = db.Column(db.String(64), nullable=False, unique=True, index=True)
    raison = db.Column(db.String(200), nullable=False, default='')
    cree_le = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    expire_le = db.Column(db.DateTime, nullable=True)     # None = permanent



    
class PasswordResetToken(db.Model):
    """Jeton de réinitialisation. Stocke le HASH SHA-256 du jeton (64 caractères), jamais le jeton lui-même."""
    __tablename__ = 'password_reset_token'

    id         = db.Column(db.Integer, primary_key=True)
    ecole_id   = db.Column(db.Integer, db.ForeignKey('ecole.id'), nullable=False)
    token      = db.Column(db.String(64), unique=True, nullable=False, index=True)
    expires_at = db.Column(db.DateTime, nullable=False)
    used       = db.Column(db.Boolean, default=False)

    ecole = db.relationship('Ecole', backref=db.backref('reset_tokens', lazy=True))

