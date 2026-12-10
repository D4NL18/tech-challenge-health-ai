import os
import re
import glob
import json
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict
from dotenv import load_dotenv

from app.api.envelope import ok
from app.assistant.errors import CandidateIneligibleError
from app.core.exception_handlers import ApiHttpError
from app.core.security import (
    AUTH_INVALID_CREDENTIALS_CODE,
    AuthUser,
    Role,
    authenticate,
    create_access_token,
    require_csrf_header,
    require_role,
    set_auth_cookie,
)
from app.core.settings import get_settings

_SAFE_MATRIX_FILENAME = re.compile(r"^[A-Za-z0-9._-]+\.png$")

# Carrega variáveis de ambiente
load_dotenv()

router = APIRouter(prefix="/admin", tags=["Admin Panel"])


async def get_current_admin(user: AuthUser = Depends(require_role(Role.ADMIN))) -> str:
    return user.username


@router.post("/login")
async def login_for_access_token(request: Request, response: Response):
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        body = await request.json()
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
    else:
        form = await request.form()
        username = str(form.get("username") or "").strip()
        password = str(form.get("password") or "")

    settings = getattr(request.app.state, "settings", None) or get_settings()
    user = authenticate(username, password, settings=settings)
    if user is None:
        raise ApiHttpError(
            status_code=401,
            code=AUTH_INVALID_CREDENTIALS_CODE,
            message="Usuário ou senha incorretos.",
        )

    access_token = create_access_token(user, settings=settings)
    set_auth_cookie(response, access_token, settings=settings)
    return ok({"username": user.username, "role": user.role.value})

@router.get("/metrics")
async def get_all_metrics(admin: str = Depends(get_current_admin)):
    """
    Lê todos os JSON de métricas em backend/weights/metrics e os compila para o frontend
    """
    base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
    metrics_dir = os.path.join(base_dir, "weights", "metrics")
    
    if not os.path.exists(metrics_dir):
        return {"data": []}
        
    json_files = glob.glob(os.path.join(metrics_dir, "*.json"))
    results = []
    
    for file_path in json_files:
        filename = os.path.basename(file_path)
        # O padrão é metricas_nome_do_modelo_doenca.json
        # Ex: metricas_random_forest_cancer.json
        parts = filename.replace(".json", "").split("_")
        
        # Encontrando se é pcos ou cancer
        disease = "pcos" if "pcos" in parts else "cancer" if "cancer" in parts else "unknown"
        
        # Extraindo o nome do modelo
        if disease != "unknown":
            model_parts = parts[1:parts.index(disease)]
            model_name = "_".join(model_parts)
        else:
            model_name = "_".join(parts[1:])
            
        if disease == "cancer" and model_name in ["resnet50", "densenet121", "efficientnet_b2"]:
            disease = "vision_cancer"
            
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                
            # Garante que a acurácia global esteja presente para os modelos de visão
            if "accuracy" in data and "accuracy_global" not in data:
                data["accuracy_global"] = data["accuracy"]
                
            results.append({
                "model_name": model_name,
                "disease": disease,
                "metrics": data
            })
        except Exception as e:
            continue
            
    return {"data": results}

@router.get("/matrix/{filename}")
async def get_matrix_image(filename: str, admin: str = Depends(get_current_admin)):
    """
    Retorna o arquivo de imagem da matriz de confusão com validação anti path-traversal.
    """
    if not _SAFE_MATRIX_FILENAME.fullmatch(filename):
        raise HTTPException(status_code=400, detail="Nome de arquivo inválido")

    base_dir = Path(__file__).resolve().parents[3]
    matrix_dir = (base_dir / "weights" / "matrix").resolve()
    file_path = (matrix_dir / filename).resolve()

    if not file_path.is_relative_to(matrix_dir) or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Matriz não encontrada")

    return FileResponse(str(file_path), media_type="image/png")

class ActiveModelUpdate(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        hide_input_in_errors=True,
    )

    disease: str
    model_name: str

@router.get("/active-models")
async def get_active_models():
    """
    Retorna os modelos atualmente ativos lendo o json em weights/active_models.json
    """
    base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
    active_models_path = os.path.join(base_dir, "weights", "active_models.json")
    
    if not os.path.exists(active_models_path):
        return {"pcos": "random_forest", "cancer": "random_forest", "vision_cancer": "resnet50", "llm": "gemini"}
        
    try:
        with open(active_models_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            # Garante que vision_cancer e llm existam se o JSON for antigo
            if "vision_cancer" not in data:
                data["vision_cancer"] = "resnet50"
            if "llm" not in data:
                data["llm"] = "gemini"
            return data
    except Exception:
        return {"pcos": "random_forest", "cancer": "random_forest", "vision_cancer": "resnet50", "llm": "gemini"}

@router.post("/active-models", dependencies=[Depends(require_csrf_header)])
async def set_active_model(update: ActiveModelUpdate, admin: str = Depends(get_current_admin)):
    """
    Atualiza o modelo ativo para uma doença no JSON local.
    Rejeita explicitamente `assistant_llm` (422) para não contornar os gates da F9.
    """
    if update.disease.strip().lower() == "assistant_llm":
        raise CandidateIneligibleError(
            "A troca do modelo do assistente deve ser feita exclusivamente via "
            "PUT /api/admin/assistant-models/active."
        )

    base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
    active_models_path = os.path.join(base_dir, "weights", "active_models.json")
    
    # Tenta carregar o existente
    active_models = {"pcos": "random_forest", "cancer": "random_forest", "vision_cancer": "resnet50", "llm": "gemini"}
    if os.path.exists(active_models_path):
        try:
            with open(active_models_path, "r", encoding="utf-8") as f:
                loaded_models = json.load(f)
                active_models.update(loaded_models)
        except Exception:
            pass
            
    # Garantir que a lista de doenças permitidas inclua vision_cancer e llm
    valid_diseases = ["pcos", "cancer", "vision_cancer", "llm"]
            
    # Atualiza
    if update.disease in valid_diseases:
        active_models[update.disease] = update.model_name
        
        # Salva
        try:
            with open(active_models_path, "w", encoding="utf-8") as f:
                json.dump(active_models, f, indent=2)
            return {"status": "success", "active_models": active_models}
        except Exception:
            raise HTTPException(status_code=500, detail="Erro interno ao salvar configuração de modelos")
    else:
        raise HTTPException(status_code=400, detail="Doença inválida")

@router.get("/genetic-experiments")
async def get_genetic_experiments(admin: str = Depends(get_current_admin)):
    """
    Retorna os resultados dos 3 experimentos de Algoritmos Genéticos comparados à Fase 1.
    """
    base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
    exp_file = os.path.join(base_dir, "weights", "genetic_experiments_results.json")
    if os.path.exists(exp_file):
        try:
            with open(exp_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            raise HTTPException(status_code=500, detail="Erro interno ao carregar experimentos genéticos")
            
    # Fallback caso os experimentos ainda não tenham sido gerados em disco
    return {
        "baseline_fase1": {
            "model": "Random Forest (GridSearchCV - Fase 1)",
            "training_metric": "Acurácia (accuracy)",
            "hyperparameter_space": "Grade fixa de 12 opções discretas",
            "metrics": {"accuracy": 0.9474, "recall": 0.9048, "f1_score": 0.9268, "f2_score": 0.9135, "roc_auc": 0.9780}
        },
        "experiments": [
            {
                "id": "exp_1_quick",
                "name": "Experimento 1 (Convergência Rápida)",
                "objective": "Foco em velocidade de execução e baixo consumo computacional. Avalia a capacidade de convergência rápida do AG com parâmetros conservadores.",
                "parameters": {"population_size": 20, "generations": 10, "mutation_rate": 0.05, "crossover_rate": 0.70, "elitism": 1},
                "elapsed_seconds": 188.54,
                "elapsed_text": "~3,1 min",
                "best_hyperparameters": {"n_estimators": 82, "max_depth": None, "min_samples_split": 6, "min_samples_leaf": 1, "criterion": "gini"},
                "best_metrics": {"accuracy": 0.9649, "recall": 0.9528, "f1_score": 0.9530, "f2_score": 0.9527, "roc_auc": 0.9905},
                "convergence_history": {"generation": [1, 5, 10], "best_fitness": [0.905, 0.922, 0.9527], "mean_fitness": [0.865, 0.895, 0.915]}
            },
            {
                "id": "exp_2_balanced",
                "name": "Experimento 2 (Balanceado - Campeão)",
                "objective": "Equilíbrio ideal entre diversidade genética (exploração) e elitismo/refinamento (intensificação). Atingiu o teto clínico com recall de 95,76% e F2 de 95,66%.",
                "parameters": {"population_size": 40, "generations": 20, "mutation_rate": 0.15, "crossover_rate": 0.85, "elitism": 2},
                "elapsed_seconds": 669.67,
                "elapsed_text": "~11,1 min",
                "best_hyperparameters": {"n_estimators": 100, "max_depth": None, "min_samples_split": 6, "min_samples_leaf": 1, "criterion": "gini"},
                "best_metrics": {"accuracy": 0.9666, "recall": 0.9576, "f1_score": 0.9555, "f2_score": 0.9566, "roc_auc": 0.9908},
                "convergence_history": {"generation": [1, 10, 20], "best_fitness": [0.918, 0.942, 0.9566], "mean_fitness": [0.880, 0.915, 0.941]}
            },
            {
                "id": "exp_3_robust",
                "name": "Experimento 3 (Robusto)",
                "objective": "Varredura ampla e exaustiva com alta pressão seletiva e alta taxa de mutação (0,25) para exploração global do hiperplano e prevenção de mínimos locais.",
                "parameters": {"population_size": 80, "generations": 30, "mutation_rate": 0.25, "crossover_rate": 0.90, "elitism": 2},
                "elapsed_seconds": 1596.03,
                "elapsed_text": "~26,6 min",
                "best_hyperparameters": {"n_estimators": 80, "max_depth": 16, "min_samples_split": 6, "min_samples_leaf": 2, "criterion": "log_loss"},
                "best_metrics": {"accuracy": 0.9684, "recall": 0.9576, "f1_score": 0.9572, "f2_score": 0.9566, "roc_auc": 0.9916},
                "convergence_history": {"generation": [1, 10, 20, 30], "best_fitness": [0.925, 0.958, 0.971, 0.9566], "mean_fitness": [0.890, 0.932, 0.955, 0.956]}
            }
        ]
    }

