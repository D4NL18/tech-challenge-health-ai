import { Injectable, inject } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';
import { environment } from '../../environments/environment';
import {
  ActivateModelResult,
  ApiEnvelope,
  AssistantMetrics,
  AssistantModelsOverview,
  MetricsWindow,
  ModelStatus
} from '../models/assistant.models';

export interface LegacyActiveModels {
  pcos: string;
  cancer: string;
  vision_cancer: string;
  llm: string;
}

export interface LegacyMetricsEntry {
  disease: string;
  model_name: string;
  metrics: {
    accuracy_global: number;
    roc_auc?: number;
  };
}

export interface LegacyMetricsResponse {
  data: LegacyMetricsEntry[];
}

export interface LegacySetActiveResponse {
  active_models: LegacyActiveModels;
}

@Injectable({
  providedIn: 'root'
})
export class AdminService {
  private readonly http = inject(HttpClient);
  private readonly apiUrl = `${environment.secureApiUrl}/admin`;
  private readonly assistantUrl = `${environment.secureApiUrl}/v1/assistant`;

  getMetrics(): Observable<LegacyMetricsResponse> {
    return this.http.get<LegacyMetricsResponse>(`${this.apiUrl}/metrics`);
  }

  getMatrixUrl(filename: string): string {
    return `${this.apiUrl}/matrix/${filename}`;
  }

  getActiveModels(): Observable<LegacyActiveModels> {
    return this.http.get<LegacyActiveModels>(`${this.apiUrl}/active-models`);
  }

  setActiveModel(disease: string, model_name: string): Observable<LegacySetActiveResponse> {
    return this.http.post<LegacySetActiveResponse>(`${this.apiUrl}/active-models`, {
      disease,
      model_name
    });
  }

  getGeneticExperiments(): Observable<Record<string, unknown>> {
    return this.http.get<Record<string, unknown>>(`${this.apiUrl}/genetic-experiments`);
  }

  listAssistantModels(): Observable<ApiEnvelope<AssistantModelsOverview>> {
    return this.http.get<ApiEnvelope<AssistantModelsOverview>>(
      `${this.apiUrl}/assistant-models`
    );
  }

  activateAssistantModel(candidateId: string): Observable<ApiEnvelope<ActivateModelResult>> {
    return this.http.put<ApiEnvelope<ActivateModelResult>>(
      `${this.apiUrl}/assistant-models/active`,
      { candidate_id: candidateId }
    );
  }

  getAssistantMetrics(window: MetricsWindow = '24h'): Observable<ApiEnvelope<AssistantMetrics>> {
    const params = new HttpParams().set('window', window);
    return this.http.get<ApiEnvelope<AssistantMetrics>>(
      `${this.apiUrl}/assistant-metrics`,
      { params }
    );
  }

  getModelStatus(): Observable<ApiEnvelope<ModelStatus>> {
    return this.http.get<ApiEnvelope<ModelStatus>>(`${this.assistantUrl}/model-status`);
  }
}
