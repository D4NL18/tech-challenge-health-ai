import { Injectable, inject } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';
import { environment } from '../../environments/environment';
import {
  ApiEnvelope,
  AskPayload,
  AssistantAnswer,
  ClinicalAlert,
  DecisionPayload,
  FlowStatus,
  ModelStatus
} from '../models/assistant.models';

export interface ListAlertsParams {
  limit?: number;
  offset?: number;
  patient_code?: string;
  resolved?: boolean;
}

@Injectable({
  providedIn: 'root'
})
export class AssistantService {
  private readonly http = inject(HttpClient);
  private readonly baseUrl = `${environment.secureApiUrl}/v1/assistant`;

  ask(payload: AskPayload): Observable<ApiEnvelope<AssistantAnswer>> {
    const body: AskPayload = {
      question: payload.question.trim()
    };
    if (payload.patient_code && payload.patient_code.trim()) {
      body.patient_code = payload.patient_code.trim().toUpperCase();
    }
    if (payload.session_id) {
      body.session_id = payload.session_id;
    }
    return this.http.post<ApiEnvelope<AssistantAnswer>>(`${this.baseUrl}/ask`, body);
  }

  startIntake(patientCode: string): Observable<ApiEnvelope<FlowStatus>> {
    return this.http.post<ApiEnvelope<FlowStatus>>(`${this.baseUrl}/flows/patient-intake`, {
      patient_code: patientCode.trim().toUpperCase()
    });
  }

  getFlow(threadId: string): Observable<ApiEnvelope<FlowStatus>> {
    return this.http.get<ApiEnvelope<FlowStatus>>(
      `${this.baseUrl}/flows/${encodeURIComponent(threadId)}`
    );
  }

  advanceFlow(threadId: string): Observable<ApiEnvelope<FlowStatus>> {
    return this.http.post<ApiEnvelope<FlowStatus>>(
      `${this.baseUrl}/flows/${encodeURIComponent(threadId)}/advance`,
      {}
    );
  }

  decideFlow(threadId: string, payload: DecisionPayload): Observable<ApiEnvelope<FlowStatus>> {
    const body: DecisionPayload = {
      decision: payload.decision
    };
    if (payload.comment && payload.comment.trim()) {
      body.comment = payload.comment.trim();
    }
    return this.http.post<ApiEnvelope<FlowStatus>>(
      `${this.baseUrl}/flows/${encodeURIComponent(threadId)}/decision`,
      body
    );
  }

  listAlerts(params?: ListAlertsParams): Observable<ApiEnvelope<ClinicalAlert[]>> {
    let httpParams = new HttpParams();
    if (params?.limit !== undefined) {
      httpParams = httpParams.set('limit', String(params.limit));
    }
    if (params?.offset !== undefined) {
      httpParams = httpParams.set('offset', String(params.offset));
    }
    if (params?.patient_code) {
      httpParams = httpParams.set('patient_code', params.patient_code.trim().toUpperCase());
    }
    if (params?.resolved !== undefined) {
      httpParams = httpParams.set('resolved', String(params.resolved));
    }
    return this.http.get<ApiEnvelope<ClinicalAlert[]>>(`${this.baseUrl}/alerts`, {
      params: httpParams
    });
  }

  getModelStatus(): Observable<ApiEnvelope<ModelStatus>> {
    return this.http.get<ApiEnvelope<ModelStatus>>(`${this.baseUrl}/model-status`);
  }
}
