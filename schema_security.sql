-- =============================================================================
-- Registre AZ - Sécurité et intégrité en base (à exécuter APRÈS schema.sql)
-- =============================================================================
BEGIN;

-- 1. Authentification : colonnes nécessaires à AbstractBaseUser ---------------
ALTER TABLE utilisateur
    ADD COLUMN IF NOT EXISTS password   VARCHAR(128) NOT NULL DEFAULT '!',
    ADD COLUMN IF NOT EXISTS last_login TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS mfa_secret TEXT;

-- 2. Pièces : taille du fichier (cahier des charges §4) -----------------------
ALTER TABLE piece_jointe ADD COLUMN IF NOT EXISTS taille BIGINT;

-- 3. Valeurs de statut contrôlées ---------------------------------------------
ALTER TABLE dossier
    ADD CONSTRAINT chk_dossier_statut
    CHECK (statut IN ('actif', 'archive', 'cloture'));
ALTER TABLE renseignement
    ADD CONSTRAINT chk_renseignement_statut
    CHECK (statut IN ('brouillon', 'soumis', 'valide', 'rejete'));

-- 4. Une seule habilitation effective par période -----------------------------
CREATE EXTENSION IF NOT EXISTS btree_gist;
ALTER TABLE habilitation
    ADD CONSTRAINT excl_habilitation_periode
    EXCLUDE USING gist (
        utilisateur_id WITH =,
        tstzrange(debut, fin) WITH &&
    );

-- 5. Recherche plein texte (index utilisé par les requêtes FTS) ---------------
CREATE INDEX idx_renseignement_fts ON renseignement
    USING gin (to_tsvector('french',
        coalesce(titre, '') || ' ' || coalesce(resume, '')));
CREATE INDEX idx_version_fts ON version
    USING gin (to_tsvector('french', coalesce(contenu, '')));
CREATE INDEX idx_renseignement_source_fts ON renseignement_source
    USING gin (to_tsvector('french', coalesce(passage, '')));
CREATE INDEX idx_source_fts ON source
    USING gin (to_tsvector('french', coalesce(titre, '')));

-- 6. Fonctions de blocage -----------------------------------------------------
CREATE OR REPLACE FUNCTION az_refuse_modification() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Table % en ajout seul : % interdit', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;

-- journal_acces : INSERT seul (même pour le propriétaire de la table)
CREATE TRIGGER trg_journal_append_only
    BEFORE UPDATE OR DELETE ON journal_acces
    FOR EACH ROW EXECUTE FUNCTION az_refuse_modification();
CREATE TRIGGER trg_journal_no_truncate
    BEFORE TRUNCATE ON journal_acces
    FOR EACH STATEMENT EXECUTE FUNCTION az_refuse_modification();

-- validation et piece_jointe : on ne les modifie jamais
CREATE TRIGGER trg_validation_append_only
    BEFORE UPDATE OR DELETE ON validation
    FOR EACH ROW EXECUTE FUNCTION az_refuse_modification();
CREATE TRIGGER trg_piece_jointe_immuable
    BEFORE UPDATE OR DELETE ON piece_jointe
    FOR EACH ROW EXECUTE FUNCTION az_refuse_modification();

-- 7. Version validée non modifiable -------------------------------------------
CREATE OR REPLACE FUNCTION az_version_validee_figee() RETURNS trigger AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM validation
               WHERE version_id = OLD.id AND decision = 'accepté') THEN
        RAISE EXCEPTION 'Version % validée : modification interdite', OLD.id
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_version_figee
    BEFORE UPDATE OR DELETE ON version
    FOR EACH ROW EXECUTE FUNCTION az_version_validee_figee();

-- 8. Séparation des tâches : réviseur != auteur -------------------------------
CREATE OR REPLACE FUNCTION az_controle_reviseur() RETURNS trigger AS $$
DECLARE v_auteur BIGINT;
BEGIN
    SELECT auteur_id INTO v_auteur FROM renseignement WHERE id = NEW.renseignement_id;
    IF v_auteur = NEW.reviseur_id THEN
        RAISE EXCEPTION 'Le réviseur ne peut pas valider son propre renseignement'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM version
                   WHERE id = NEW.version_id AND renseignement_id = NEW.renseignement_id) THEN
        RAISE EXCEPTION 'La version % n''appartient pas au renseignement %',
            NEW.version_id, NEW.renseignement_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_validation_reviseur
    BEFORE INSERT ON validation
    FOR EACH ROW EXECUTE FUNCTION az_controle_reviseur();

-- 9. Niveau d'un renseignement >= niveau de son dossier -----------------------
CREATE OR REPLACE FUNCTION az_controle_niveau() RETURNS trigger AS $$
BEGIN
    IF NEW.niveau < (SELECT niveau FROM dossier WHERE id = NEW.dossier_id) THEN
        RAISE EXCEPTION 'Le niveau du renseignement doit être >= à celui du dossier'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_renseignement_niveau
    BEFORE INSERT OR UPDATE OF niveau, dossier_id ON renseignement
    FOR EACH ROW EXECUTE FUNCTION az_controle_niveau();

-- 10. Cloisonnement par organisme (défense en profondeur) ---------------------
CREATE OR REPLACE FUNCTION az_user_same_org(target_unite_id BIGINT)
RETURNS BOOLEAN
LANGUAGE SQL
STABLE
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM utilisateur acteur
        JOIN unite_org unite_acteur ON unite_acteur.id = acteur.unite_id
        JOIN unite_org unite_cible ON unite_cible.id = target_unite_id
        WHERE acteur.id = NULLIF(current_setting('app.user_id', TRUE), '')::BIGINT
          AND unite_acteur.organisme_id = unite_cible.organisme_id
    );
$$;

CREATE OR REPLACE FUNCTION az_dossier_same_org(target_dossier_id BIGINT)
RETURNS BOOLEAN
LANGUAGE SQL
STABLE
AS $$
    SELECT EXISTS (
        SELECT 1 FROM dossier cible
        WHERE cible.id = target_dossier_id
          AND az_user_same_org(cible.unite_id)
    );
$$;

ALTER TABLE dossier ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS az_dossier_organisme ON dossier;
CREATE POLICY az_dossier_organisme ON dossier
    USING (az_user_same_org(unite_id))
    WITH CHECK (az_user_same_org(unite_id));

ALTER TABLE renseignement ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS az_renseignement_organisme ON renseignement;
CREATE POLICY az_renseignement_organisme ON renseignement
    USING (az_dossier_same_org(dossier_id))
    WITH CHECK (az_dossier_same_org(dossier_id));

ALTER TABLE dossier_compartiment ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS az_dossier_compartiment_organisme ON dossier_compartiment;
CREATE POLICY az_dossier_compartiment_organisme ON dossier_compartiment
    USING (az_dossier_same_org(dossier_id))
    WITH CHECK (az_dossier_same_org(dossier_id));

ALTER TABLE affectation_dossier ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS az_affectation_organisme ON affectation_dossier;
CREATE POLICY az_affectation_organisme ON affectation_dossier
    USING (az_dossier_same_org(dossier_id))
    WITH CHECK (az_dossier_same_org(dossier_id));

ALTER TABLE autorisation_dossier ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS az_autorisation_organisme ON autorisation_dossier;
CREATE POLICY az_autorisation_organisme ON autorisation_dossier
    USING (az_dossier_same_org(dossier_id))
    WITH CHECK (az_dossier_same_org(dossier_id));

ALTER TABLE blocage ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS az_blocage_organisme ON blocage;
CREATE POLICY az_blocage_organisme ON blocage
    USING (az_dossier_same_org(dossier_id))
    WITH CHECK (az_dossier_same_org(dossier_id));

ALTER TABLE renseignement_source ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS az_renseignement_source_organisme ON renseignement_source;
CREATE POLICY az_renseignement_source_organisme ON renseignement_source
    USING (EXISTS (
        SELECT 1 FROM renseignement r
        WHERE r.id = renseignement_id AND az_dossier_same_org(r.dossier_id)
    ))
    WITH CHECK (EXISTS (
        SELECT 1 FROM renseignement r
        WHERE r.id = renseignement_id AND az_dossier_same_org(r.dossier_id)
    ));

ALTER TABLE source ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS az_source_organisme ON source;
CREATE POLICY az_source_organisme ON source
    USING (EXISTS (
        SELECT 1 FROM renseignement_source rs
        JOIN renseignement r ON r.id = rs.renseignement_id
        WHERE rs.source_id = source.id AND az_dossier_same_org(r.dossier_id)
    ))
    WITH CHECK (TRUE);

ALTER TABLE piece_jointe ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS az_piece_organisme ON piece_jointe;
CREATE POLICY az_piece_organisme ON piece_jointe
    USING (EXISTS (
        SELECT 1 FROM renseignement_source rs
        JOIN renseignement r ON r.id = rs.renseignement_id
        WHERE rs.source_id = piece_jointe.source_id
          AND az_dossier_same_org(r.dossier_id)
    ))
    WITH CHECK (EXISTS (
        SELECT 1 FROM renseignement_source rs
        JOIN renseignement r ON r.id = rs.renseignement_id
        WHERE rs.source_id = piece_jointe.source_id
          AND az_dossier_same_org(r.dossier_id)
    ));

ALTER TABLE version ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS az_version_organisme ON version;
CREATE POLICY az_version_organisme ON version
    USING (EXISTS (
        SELECT 1 FROM renseignement r
        WHERE r.id = renseignement_id AND az_dossier_same_org(r.dossier_id)
    ))
    WITH CHECK (EXISTS (
        SELECT 1 FROM renseignement r
        WHERE r.id = renseignement_id AND az_dossier_same_org(r.dossier_id)
    ));

ALTER TABLE validation ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS az_validation_organisme ON validation;
CREATE POLICY az_validation_organisme ON validation
    USING (EXISTS (
        SELECT 1 FROM renseignement r
        WHERE r.id = renseignement_id AND az_dossier_same_org(r.dossier_id)
    ))
    WITH CHECK (EXISTS (
        SELECT 1 FROM renseignement r
        WHERE r.id = renseignement_id AND az_dossier_same_org(r.dossier_id)
    ));

ALTER TABLE diffusion ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS az_diffusion_organisme ON diffusion;
CREATE POLICY az_diffusion_organisme ON diffusion
    USING (EXISTS (
        SELECT 1 FROM renseignement r
        WHERE r.id = renseignement_id AND az_dossier_same_org(r.dossier_id)
    ))
    WITH CHECK (EXISTS (
        SELECT 1 FROM renseignement r
        WHERE r.id = renseignement_id AND az_dossier_same_org(r.dossier_id)
    ));

ALTER TABLE journal_acces ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS az_journal_acces_acteur ON journal_acces;
CREATE POLICY az_journal_acces_acteur ON journal_acces
    USING (acteur_id = NULLIF(current_setting('app.user_id', TRUE), '')::BIGINT)
    WITH CHECK (
        acteur_id IS NULL
        OR acteur_id = NULLIF(current_setting('app.user_id', TRUE), '')::BIGINT
    );

COMMIT;

-- Le rôle az_app et ses droits sont provisionnés par provision_app_role.sql.