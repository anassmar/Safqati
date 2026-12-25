from fastapi import APIRouter, Depends , HTTPException
from sqlalchemy.orm import Session
from typing import List
from routers.auth import get_current_user
from database import get_db
from models import Tender , CompanyAccount , TenderDocuments , Company , Alert
from schemas import TenderResponse
from services.celery_worker import tache_scraping_asynchrone ,  tache_scraping_asynchrone, tache_parsing_asynchrone
from services.celery_worker import (
    tache_scraping_asynchrone,
    tache_parsing_asynchrone,
    tache_analyser_dce_en_attente,
)

router = APIRouter(prefix="/api", tags=["Offres & Scraping"])


@router.post("/lancer-extraction")
def declencher_extraction(current_user: CompanyAccount = Depends(get_current_user) , db: Session = Depends(get_db)):
    company = db.query(Company).filter(Company.id_compte == current_user.id_compte).first()
    if not company:
        raise HTTPException(
            status_code=404,
            detail="Profil entreprise introuvable"
        )

    tache = tache_scraping_asynchrone.delay(str(company.id_profil))
    return {
        "message": "Scraping lancé en arrière-plan",
        "task_id": tache.id,
    }


@router.get("/Afficher-mes-offres", response_model=List[TenderResponse])
def get_offers(
    db: Session = Depends(get_db),
    current_user: CompanyAccount = Depends(get_current_user)
):
  # recuperation du profil d'utilisateur courant
  company = db.query(Company).filter(Company.id_compte == current_user.id_compte).first()
  if not company:
        return []
  return (
        db.query(Tender)
        .join(Alert, Alert.reference_offre == Tender.reference_id)
        .filter(Alert.id_profil == company.id_profil)
        .all()
         )

@router.post("/lancer-parsing", status_code=202)
def declencher_parsing(
    current_user: CompanyAccount = Depends(get_current_user),
    db: Session = Depends(get_db)
):

    company = db.query(Company).filter(
        Company.id_compte == current_user.id_compte
    ).first()

    if not company:
        raise HTTPException(
            status_code=404,
            detail="Profil entreprise introuvable"
        )

    tache = tache_parsing_asynchrone.delay(
        str(company.id_profil)
    )

    return {
        "message": "Préparation des DCE lancée",
        "task_id": tache.id
    }



@router.post("/tenders/analyser-en-attente", status_code=202)
def declencher_analyse_en_attente(
    current_user: CompanyAccount = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    company = db.query(Company).filter(
        Company.id_compte == current_user.id_compte
    ).first()

    if not company:
        raise HTTPException(
            status_code=404,
            detail="Profil entreprise introuvable"
        )

    tache = tache_analyser_dce_en_attente.delay()

    return {
        "message": "Analyse IA des DCE lancée",
        "task_id": tache.id
    }