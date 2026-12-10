import {
  ChangeDetectionStrategy,
  Component,
  OnDestroy,
  OnInit,
  computed,
  inject,
  signal
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { HttpErrorResponse } from '@angular/common/http';
import { Router } from '@angular/router';
import {
  ApiErrorPayload,
  AskPayload,
  AssistantAnswer,
  ClinicalAlert,
  DecisionPayload,
  EDUCATIONAL_NOTICE_DEFAULT,
  FlowStatus,
  ModelStatus
} from '../../models/assistant.models';
import { AssistantService } from '../../services/assistant.service';
import { AuthService } from '../../services/auth.service';
import { GuardrailBadgeComponent } from '../../components/assistant/guardrail-badge/guardrail-badge.component';
import { TraceIdChipComponent } from '../../components/assistant/trace-id-chip/trace-id-chip.component';
import { CitationCardComponent } from '../../components/assistant/citation-card/citation-card.component';
import { AlertListComponent } from '../../components/assistant/alert-list/alert-list.component';
import { ApprovalDialogComponent } from '../../components/assistant/approval-dialog/approval-dialog.component';

export interface ChatTurn {
  id: string;
  role: 'user' | 'assistant';
  text: string;
  patientCode?: string | null;
  answer?: AssistantAnswer;
  traceId?: string;
  model?: string;
  modelVersion?: string;
  timestamp: string;
}

export interface TimelineStep {
  key: string;
  label: string;
  state: 'done' | 'current' | 'pending';
}

const PATIENT_CODE_REGEX = /^PAC-\d{3,}$/;

@Component({
  selector: 'app-medical-assistant',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    GuardrailBadgeComponent,
    TraceIdChipComponent,
    CitationCardComponent,
    AlertListComponent,
    ApprovalDialogComponent
  ],
  templateUrl: './medical-assistant.component.html',
  styleUrls: ['./medical-assistant.component.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush
})
export class MedicalAssistantComponent implements OnInit, OnDestroy {
  private readonly assistantService = inject(AssistantService);
  private readonly authService = inject(AuthService);
  private readonly router = inject(Router);

  readonly defaultNotice = EDUCATIONAL_NOTICE_DEFAULT;
  readonly promptSuggestions: readonly string[] = [
    'Qual a conduta recomendada no protocolo para lesão BI-RADS 4?',
    'Quais critérios clínicos definem rastreamento prioritário na SOP?'
  ];

  // Navigation / Tabs
  readonly activeSideTab = signal<'flow' | 'alerts'>('flow');
  readonly activeMobileTab = signal<'chat' | 'flow' | 'alerts'>('chat');

  // Auth
  readonly currentUser = this.authService.user;
  readonly canDecide = computed(() => this.authService.hasRole('MEDICO'));

  // Model status & warmup polling
  readonly modelStatus = signal<ModelStatus | null>(null);
  readonly pendingAskPayload = signal<AskPayload | null>(null);
  private pollTimerId: ReturnType<typeof setTimeout> | null = null;

  // Chat state
  readonly messages = signal<ChatTurn[]>([]);
  readonly question = signal<string>('');
  readonly chatPatientCode = signal<string>('');
  readonly chatPatientCodeError = signal<string | null>(null);
  readonly isAsking = signal<boolean>(false);
  readonly waitingWarmup = signal<boolean>(false);
  readonly chatError = signal<{ message: string; traceId: string | null } | null>(null);
  private lastFailedPayload: AskPayload | null = null;

  // Flow state
  readonly flowPatientCode = signal<string>('PAC-001');
  readonly flowPatientCodeError = signal<string | null>(null);
  readonly activeFlow = signal<FlowStatus | null>(null);
  readonly activeFlowTraceId = signal<string | null>(null);
  readonly flowLoading = signal<boolean>(false);
  readonly flowError = signal<{ message: string; traceId: string | null } | null>(null);

  // Approval dialog state
  readonly approvalDialogOpen = signal<boolean>(false);
  readonly decisionSubmitting = signal<boolean>(false);
  readonly decisionError = signal<string | null>(null);

  // Alerts state
  readonly alerts = signal<ClinicalAlert[]>([]);
  readonly alertsTotal = signal<number>(0);
  readonly alertsLimit = signal<number>(20);
  readonly alertsOffset = signal<number>(0);
  readonly alertsLoading = signal<boolean>(false);
  readonly alertsError = signal<string | null>(null);

  readonly canSend = computed<boolean>(() => {
    const q = this.question().trim();
    return q.length >= 1 && q.length <= 1000 && !this.isAsking() && !this.waitingWarmup();
  });

  readonly flowTimeline = computed<TimelineStep[]>(() => {
    const flow = this.activeFlow();
    if (!flow) {
      return [];
    }

    const stages: Array<{ key: string; label: string }> = [
      { key: 'intake', label: 'Prontuário minimizado e regras de alerta' },
      { key: 'retrieve', label: 'Recuperação de protocolos (RAG)' },
      { key: 'draft', label: 'Elaboração de sugestão clínica (LLM)' },
      { key: 'approval', label: 'Validação médica obrigatória' }
    ];

    let activeIndex = 0;
    if (flow.next_action === 'done') {
      activeIndex = stages.length;
    } else if (flow.next_action === 'await_human' || flow.stage === 'human_approval') {
      activeIndex = 3;
    } else if (flow.next_action === 'advance' || flow.stage === 'ready_for_draft') {
      activeIndex = 2;
    } else {
      activeIndex = 1;
    }

    return stages.map((step, idx) => ({
      ...step,
      state: idx < activeIndex ? 'done' : idx === activeIndex ? 'current' : 'pending'
    }));
  });

  ngOnInit(): void {
    this.fetchModelStatus(true);
    this.loadAlerts(0);
  }

  ngOnDestroy(): void {
    this.clearPollTimer();
  }

  logout(): void {
    this.authService.logout().subscribe(() => {
      this.router.navigate(['/admin/login']);
    });
  }

  onQuestionFocus(): void {
    const current = this.modelStatus();
    if (!current || current.status === 'COLD' || current.status === 'LOADING') {
      this.fetchModelStatus(true);
    }
  }

  onChatPatientCodeChange(value: string): void {
    this.chatPatientCode.set(value);
    if (this.chatPatientCodeError()) {
      this.chatPatientCodeError.set(null);
    }
  }

  onFlowPatientCodeChange(value: string): void {
    this.flowPatientCode.set(value);
    if (this.flowPatientCodeError()) {
      this.flowPatientCodeError.set(null);
    }
  }

  applySuggestion(text: string): void {
    this.question.set(text);
    this.onQuestionFocus();
  }

  sendQuestion(event?: Event): void {
    if (event) {
      event.preventDefault();
    }
    const trimmedQuestion = this.question().trim();
    if (!trimmedQuestion || trimmedQuestion.length > 1000) {
      return;
    }

    const rawCode = this.chatPatientCode().trim().toUpperCase();
    if (rawCode && !PATIENT_CODE_REGEX.test(rawCode)) {
      this.chatPatientCodeError.set('Use o formato PAC-001 (apenas código pseudonimizado).');
      return;
    }

    const payload: AskPayload = {
      question: trimmedQuestion,
      patient_code: rawCode || null
    };

    this.messages.update((list) => [
      ...list,
      {
        id: `usr-${Date.now()}`,
        role: 'user',
        text: trimmedQuestion,
        patientCode: rawCode || null,
        timestamp: new Date().toISOString()
      }
    ]);
    this.question.set('');
    this.chatError.set(null);

    this.executeAsk(payload);
  }

  retryLastAsk(): void {
    if (this.lastFailedPayload) {
      this.chatError.set(null);
      this.executeAsk(this.lastFailedPayload);
    }
  }

  private executeAsk(payload: AskPayload): void {
    this.isAsking.set(true);
    this.waitingWarmup.set(false);
    this.lastFailedPayload = null;

    this.assistantService.ask(payload).subscribe({
      next: (res) => {
        this.isAsking.set(false);
        this.waitingWarmup.set(false);
        this.pendingAskPayload.set(null);
        this.messages.update((list) => [
          ...list,
          {
            id: `ast-${Date.now()}`,
            role: 'assistant',
            text: res.data.answer,
            answer: res.data,
            traceId: res.meta.trace_id,
            model: res.meta.model || res.data.model,
            modelVersion: res.meta.model_version,
            timestamp: res.meta.timestamp
          }
        ]);
      },
      error: (err: HttpErrorResponse) => {
        this.isAsking.set(false);
        const body = err.error as Partial<ApiErrorPayload> | null;
        if (err.status === 503 && body?.code === 'AST-022') {
          this.pendingAskPayload.set(payload);
          this.waitingWarmup.set(true);
          this.fetchModelStatus(true);
          return;
        }
        this.lastFailedPayload = payload;
        this.chatError.set({
          message: this.formatApiError(err, 'Não foi possível consultar o assistente.'),
          traceId: body?.trace_id ?? null
        });
      }
    });
  }

  private fetchModelStatus(scheduleIfWarming: boolean): void {
    this.clearPollTimer();
    this.assistantService.getModelStatus().subscribe({
      next: (res) => {
        this.modelStatus.set(res.data);
        if (res.data.status === 'READY') {
          const queued = this.pendingAskPayload();
          if (queued) {
            this.pendingAskPayload.set(null);
            this.waitingWarmup.set(false);
            this.executeAsk(queued);
          }
          return;
        }

        if (
          scheduleIfWarming &&
          (res.data.status === 'COLD' || res.data.status === 'LOADING')
        ) {
          const delayMs = Math.max(2000, Math.min((res.data.retry_after_s ?? 4) * 1000, 10000));
          this.pollTimerId = setTimeout(() => this.fetchModelStatus(true), delayMs);
        }
      },
      error: () => {
        this.waitingWarmup.set(false);
      }
    });
  }

  private clearPollTimer(): void {
    if (this.pollTimerId !== null) {
      clearTimeout(this.pollTimerId);
      this.pollTimerId = null;
    }
  }

  // Flow actions
  startIntake(event?: Event): void {
    if (event) {
      event.preventDefault();
    }
    const code = this.flowPatientCode().trim().toUpperCase();
    if (!PATIENT_CODE_REGEX.test(code)) {
      this.flowPatientCodeError.set('Informe um código válido no formato PAC-001.');
      return;
    }

    this.flowPatientCodeError.set(null);
    this.flowError.set(null);
    this.flowLoading.set(true);

    this.assistantService.startIntake(code).subscribe({
      next: (res) => {
        this.flowLoading.set(false);
        this.activeFlow.set(res.data);
        this.activeFlowTraceId.set(res.meta.trace_id);
        this.loadAlerts(this.alertsOffset());
      },
      error: (err: HttpErrorResponse) => {
        this.flowLoading.set(false);
        const body = err.error as Partial<ApiErrorPayload> | null;
        this.flowError.set({
          message: this.formatApiError(err, 'Não foi possível iniciar o fluxo clínico.'),
          traceId: body?.trace_id ?? null
        });
      }
    });
  }

  advanceActiveFlow(): void {
    const flow = this.activeFlow();
    if (!flow) {
      return;
    }
    this.flowError.set(null);
    this.flowLoading.set(true);

    this.assistantService.advanceFlow(flow.thread_id).subscribe({
      next: (res) => {
        this.flowLoading.set(false);
        this.activeFlow.set(res.data);
        this.activeFlowTraceId.set(res.meta.trace_id);
      },
      error: (err: HttpErrorResponse) => {
        this.flowLoading.set(false);
        const body = err.error as Partial<ApiErrorPayload> | null;
        this.flowError.set({
          message: this.formatApiError(err, 'Não foi possível avançar o fluxo clínico.'),
          traceId: body?.trace_id ?? null
        });
      }
    });
  }

  openApprovalDialog(): void {
    this.decisionError.set(null);
    this.approvalDialogOpen.set(true);
  }

  closeApprovalDialog(): void {
    this.approvalDialogOpen.set(false);
    this.decisionError.set(null);
  }

  submitDecision(payload: DecisionPayload): void {
    const flow = this.activeFlow();
    if (!flow) {
      return;
    }
    this.decisionSubmitting.set(true);
    this.decisionError.set(null);

    this.assistantService.decideFlow(flow.thread_id, payload).subscribe({
      next: (res) => {
        this.decisionSubmitting.set(false);
        this.approvalDialogOpen.set(false);
        this.activeFlow.set(res.data);
        this.activeFlowTraceId.set(res.meta.trace_id);
        this.loadAlerts(this.alertsOffset());
      },
      error: (err: HttpErrorResponse) => {
        this.decisionSubmitting.set(false);
        this.decisionError.set(
          this.formatApiError(err, 'Não foi possível registrar a decisão médica.')
        );
      }
    });
  }

  // Alerts
  loadAlerts(offset: number): void {
    this.alertsLoading.set(true);
    this.alertsError.set(null);
    this.alertsOffset.set(offset);

    this.assistantService
      .listAlerts({ limit: this.alertsLimit(), offset })
      .subscribe({
        next: (res) => {
          this.alertsLoading.set(false);
          this.alerts.set(res.data);
          this.alertsTotal.set(res.meta.total ?? res.data.length);
        },
        error: (err: HttpErrorResponse) => {
          this.alertsLoading.set(false);
          this.alertsError.set(
            this.formatApiError(err, 'Não foi possível carregar os alertas clínicos.')
          );
        }
      });
  }

  openFlowFromAlert(alert: ClinicalAlert): void {
    this.activeSideTab.set('flow');
    this.activeMobileTab.set('flow');
    this.flowPatientCode.set(alert.patient_code);
    this.flowError.set(null);

    if (alert.thread_id) {
      this.flowLoading.set(true);
      this.assistantService.getFlow(alert.thread_id).subscribe({
        next: (res) => {
          this.flowLoading.set(false);
          this.activeFlow.set(res.data);
          this.activeFlowTraceId.set(res.meta.trace_id);
        },
        error: () => {
          this.flowLoading.set(false);
          this.startIntake();
        }
      });
      return;
    }

    this.startIntake();
  }

  private formatApiError(err: HttpErrorResponse, fallback: string): string {
    const body = err.error as Partial<ApiErrorPayload> | null;
    if (err.status === 401) {
      return 'Sessão expirada. Faça login novamente para continuar.';
    }
    if (err.status === 403) {
      return body?.error || 'Seu perfil não tem permissão para executar esta ação.';
    }
    if (body?.code === 'AST-054') {
      return body.error || 'Cota diária de consultas do usuário atingida.';
    }
    if (body?.code === 'AST-055') {
      return body.error || 'Orçamento do assistente esgotado temporariamente.';
    }
    if (body?.code === 'AST-023') {
      return body.error || 'Tempo limite de geração excedido. Reformule a pergunta e tente novamente.';
    }
    if (err.status === 429) {
      return body?.error || 'Aguarde a resposta atual concluir ou tente novamente em instantes.';
    }
    return body?.error || fallback;
  }
}
