from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class SourceChamp(BaseModel):
    fichier: str | None = Field(None, description="Fichier source dans le DCE (ex: 02_RC/RC.pdf)")
    page: int | None = Field(None, description="Numéro de page dans le fichier source")
    extrait: str = Field(..., description="Extrait exact du texte justifiant la valeur")


class DonneesExtraitesLLM(BaseModel):
    """Extraction 1 : schéma court et strict pour les finances et délais (inchangé)."""

    budget_estime: float | None = Field(
        None, description="Montant estime du marche, en nombre (ex: 1200000)"
    )
    devise: str | None = Field(None, description="Devise du budget, ex: MAD")
    delai_valeur: int | None = Field(
        None, description="Nombre du delai d'execution, ex: 6"
    )
    delai_unite: Literal["jours", "semaines", "mois"] | None = Field(
        None, description="Unite du delai d'execution"
    )
    caution_provisoire: float | None = Field(
        None, description="Montant de la caution provisoire, en nombre"
    )
    caution_definitive_pourcentage: float | None = Field(
        None, description="Caution definitive en pourcentage, ex: 3"
    )
    caution_definitive_montant: float | None = Field(
        None, description="Caution definitive si donnee en montant, en nombre"
    )

    def delai_en_jours(self) -> int | None:
        if self.delai_valeur is None or self.delai_unite is None:
            return None
        facteur = {"jours": 1, "semaines": 7, "mois": 30}[self.delai_unite]
        return self.delai_valeur * facteur


class DetailsComplementairesLLM(BaseModel):
    """Extraction 2 : clauses générales + check-list structurée des pièces à fournir."""

    description_marche: str | None = None
    maitre_ouvrage: str | None = None
    conditions_participation: list[str] | None = None
    qualifications_exigees: list[str] | None = None
    references_exigees: list[str] | None = None
    exigences_techniques: list[str] | None = None
    moyens_humains_exiges: list[str] | None = None
    moyens_materiels_exiges: list[str] | None = None
    livrables_attendus: list[str] | None = None
    documents_a_fournir: list[str] | None = None
    dossier_administratif: list[str] | None = None
    dossier_technique: list[str] | None = None
    offre_financiere: list[str] | None = None
    criteres_evaluation: list[str] | None = None
    modalites_paiement: str | None = None
    modalites_depot: str | None = None
    date_visite_lieux: str | None = None
    penalites_retard: str | None = None


class PiecesAFournirLLM(BaseModel):
    """Extraction 3 dédiée uniquement aux pièces exigées dans le Règlement de Consultation."""

    dossier_administratif: list[str] | None = Field(
        None, description="Pièces du dossier administratif (déclaration sur l'honneur, attestation fiscale, CNSS, caution provisoire, statuts...)"
    )
    dossier_technique: list[str] | None = Field(
        None, description="Pièces du dossier technique (moyens humains, CV, matériel, attestations de référence, certificats...)"
    )
    offre_financiere: list[str] | None = Field(
        None, description="Pièces de l'offre financière (acte d'engagement, bordereau des prix, détail estimatif...)"
    )


class DonneesExtraites(DonneesExtraitesLLM, DetailsComplementairesLLM):
    sources: dict[str, SourceChamp] = Field(
        default_factory=dict,
        description="Traçabilité par champ : numéro de page et extrait source",
    )


class TexteIn(BaseModel):
    texte: str = Field(..., min_length=1, description="Texte Markdown du cahier des charges")


class TenderAnalysisResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id_dce: UUID
    reference_offre: str
    nom_fichier: str
    status: str
    donnees_extraites: Optional[DonneesExtraites | dict] = None
    message_erreur: Optional[str] = None
    date_maj: Optional[datetime] = None


class FacteurGoNoGo(BaseModel):
    critere: str
    impact: Literal["positif", "negatif", "neutre"]
    detail: str
    page_source: int | None = None


class GoNoGoResponse(BaseModel):
    reference_offre: str
    score: int = Field(..., ge=0, le=100)
    decision: Literal["GO", "A_ETUDIER", "NO_GO"]
    facteurs: list[FacteurGoNoGo]
    donnees_extraites: DonneesExtraites