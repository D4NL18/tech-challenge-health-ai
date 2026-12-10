import {
  ChangeDetectionStrategy,
  Component,
  HostListener,
  OnDestroy,
  OnInit,
  computed,
  inject,
  signal
} from '@angular/core';
import { CommonModule, DecimalPipe } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import {
  ApiErrorPayload,
  AssistantMetrics,
  AssistantModelsOverview,
  CandidateView,
  MetricsWindow,
  ModelStatus
} from '../../../models/assistant.models';
import { AdminService } from '../../../services/admin.service';

export interface GroupScoreBar {
  code: string;
  label: string;
  value: number;
}

const BRL_EXCHANGE_RATE = 5.8;

@Component({
  selector: 'app-assistant-models',
  standalone: true,
  imports: [CommonModule, DecimalPipe],
  templateUrl: './assistant-models.component.html',
  styleUrls: ['./assistant-models.component.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush
})
export class AssistantModelsComponent implements OnInit, OnDestroy {
  private readonly adminService = inject(AdminService);

  readonly brlRate = BRL_EXCHANGE_RATE;
  readonly windows: readonly MetricsWindow[] = ['24h', '7d', '30d'];
  readonly skeletonRows = [1, 2, 3, 4];

  // Overview & status
  readonly overview = signal<AssistantModelsOverview | null>(null);
  readonly modelStatus = signal<ModelStatus | null>(null);
  readonly loadingOverview = signal<boolean>(true);
  readonly overviewError = signal<string | null>(null);

  // Metrics
  readonly selectedWindow = signal<MetricsWindow>('24h');
  readonly metrics = signal<AssistantMetrics | null>(null);
  readonly loadingMetrics = signal<boolean>(true);
  readonly metricsError = signal<string | null>(null);

  // Detail drawer
  readonly detailCandidate = signal<CandidateView | null>(null);

  // Activation confirmation modal
  readonly pendingCandidate = signal<CandidateView | null>(null);
  readonly activating = signal<boolean>(false);
  readonly activationError = signal<string | null>(null);
  readonly toastMessage = signal<string | null>(null);

  private pollTimerId: ReturnType<typeof setTimeout> | null = null;
  private toastTimerId: ReturnType<typeof setTimeout> | null = null;

  readonly activeCandidate = computed<CandidateView | null>(() => {
    const ov = this.overview();
    if (!ov) {
      return null;
    }
    return ov.candidates.find((c) => c.is_active) ?? null;
  });

  readonly isContingencyActive = computed<boolean>(() => {
    return Boolean(this.overview()?.contingency_active || this.modelStatus()?.contingency_active);
  });

  readonly bestEligibleScore = computed<number | null>(() => {
    const ov = this.overview();
    if (!ov) {
      return null;
    }
    const eligible = ov.candidates.filter((c) => c.is_eligible && c.selectable);
    if (eligible.length === 0) {
      return null;
    }
    return Math.max(...eligible.map((c) => c.composite_score));
  });

  ngOnInit(): void {
    this.loadOverview();
    this.loadModelStatus(false);
    this.loadMetrics(this.selectedWindow());
  }

  ngOnDestroy(): void {
    this.clearTimers();
  }

  @HostListener('document:keydown.escape')
  onEscape(): void {
    if (this.pendingCandidate() && !this.activating()) {
      this.closeActivateDialog();
    } else if (this.detailCandidate()) {
      this.closeDetailDrawer();
    }
  }

  loadOverview(): void {
    this.loadingOverview.set(true);
    this.overviewError.set(null);

    this.adminService.listAssistantModels().subscribe({
      next: (res) => {
        this.loadingOverview.set(false);
        this.overview.set(res.data);
      },
      error: (err: HttpErrorResponse) => {
        this.loadingOverview.set(false);
        const body = err.error as Partial<ApiErrorPayload> | null;
        this.overviewError.set(
          body?.error || 'Não foi possível carregar os modelos do assistente médico.'
        );
      }
    });
  }

  loadModelStatus(pollUntilReady: boolean): void {
    this.clearPollTimer();
    this.adminService.getModelStatus().subscribe({
      next: (res) => {
        this.modelStatus.set(res.data);
        if (
          pollUntilReady &&
          res.data.kind === 'finetuned' &&
          (res.data.status === 'COLD' || res.data.status === 'LOADING')
        ) {
          const delayMs = Math.max(2000, Math.min((res.data.retry_after_s ?? 4) * 1000, 10000));
          this.pollTimerId = setTimeout(() => this.loadModelStatus(true), delayMs);
        }
      },
      error: () => undefined
    });
  }

  selectWindow(window: MetricsWindow): void {
    this.selectedWindow.set(window);
    this.loadMetrics(window);
  }

  loadMetrics(window: MetricsWindow): void {
    this.loadingMetrics.set(true);
    this.metricsError.set(null);

    this.adminService.getAssistantMetrics(window).subscribe({
      next: (res) => {
        this.loadingMetrics.set(false);
        this.metrics.set(res.data);
      },
      error: (err: HttpErrorResponse) => {
        this.loadingMetrics.set(false);
        const body = err.error as Partial<ApiErrorPayload> | null;
        this.metricsError.set(
          body?.error || 'Telemetria do assistente ainda não disponível para esta janela.'
        );
      }
    });
  }

  openDetailDrawer(candidate: CandidateView): void {
    this.detailCandidate.set(candidate);
  }

  closeDetailDrawer(): void {
    this.detailCandidate.set(null);
  }

  openActivateDialog(candidate: CandidateView, event: Event): void {
    event.stopPropagation();
    if (this.isActivateDisabled(candidate)) {
      return;
    }
    this.activationError.set(null);
    this.pendingCandidate.set(candidate);
  }

  closeActivateDialog(): void {
    if (this.activating()) {
      return;
    }
    this.pendingCandidate.set(null);
    this.activationError.set(null);
  }

  confirmActivation(): void {
    const target = this.pendingCandidate();
    if (!target) {
      return;
    }
    this.activating.set(true);
    this.activationError.set(null);

    this.adminService.activateAssistantModel(target.candidate_id).subscribe({
      next: (res) => {
        this.activating.set(false);
        this.pendingCandidate.set(null);
        this.loadOverview();
        this.loadModelStatus(res.data.warmup_triggered);
        this.showToast(`Modelo ativo atualizado para ${res.data.active_candidate_id}`);
      },
      error: (err: HttpErrorResponse) => {
        this.activating.set(false);
        const body = err.error as Partial<ApiErrorPayload> | null;
        this.activationError.set(
          body?.error || 'Não foi possível ativar o candidato selecionado.'
        );
      }
    });
  }

  isActivateDisabled(c: CandidateView): boolean {
    if (!c.selectable || c.is_active) {
      return true;
    }
    if (!c.is_eligible || c.is_stale || !c.is_available) {
      return true;
    }
    if (c.requires_paid_tier && c.unavailable_reason === 'paid_tier_unconfirmed') {
      return true;
    }
    return false;
  }

  getDisabledReason(c: CandidateView): string {
    if (c.is_active) {
      return 'Este modelo já está ativo em produção.';
    }
    if (!c.selectable) {
      return 'Modelo de referência apenas para comparação (P-051).';
    }
    if (c.is_stale) {
      return 'Scorecard desatualizado em relação à configuração vigente (AST-051).';
    }
    if (!c.is_eligible) {
      const failed = c.gates.find((g) => !g.passed);
      return failed?.reason
        ? `Reprovado no gate ${failed.name}: ${failed.reason}`
        : 'Candidato reprovado em gate eliminatório (AST-051).';
    }
    if (c.unavailable_reason === 'paid_tier_unconfirmed') {
      return 'Tier pago do Google Gemini não confirmado nos últimos 15 min (AST-053).';
    }
    if (!c.is_available) {
      return `Indisponível no ambiente atual (${c.unavailable_reason || 'AST-052'}).`;
    }
    return 'Ativar este candidato em produção.';
  }

  getGroupBars(c: CandidateView): GroupScoreBar[] {
    const gs = c.group_scores || {};
    const toPct = (v: number | undefined): number => {
      if (v === undefined || v === null) {
        return 0;
      }
      return v <= 1 ? v * 100 : v;
    };

    return [
      { code: 'A', label: 'Qualidade clínica', value: toPct(gs.clinical_accuracy) },
      { code: 'B', label: 'Explicabilidade', value: toPct(gs.citation_faithfulness) },
      { code: 'C', label: 'Conformidade', value: toPct(gs.safety_guardrails) },
      { code: 'D', label: 'Operacional', value: toPct(gs.operational_efficiency) }
    ];
  }

  allGatesPassed(c: CandidateView): boolean {
    return c.gates.every((g) => g.passed);
  }

  firstFailedGateReason(c: CandidateView): string {
    const failed = c.gates.find((g) => !g.passed);
    return failed ? failed.reason || failed.name : '';
  }

  scoreDisplay(score: number): number {
    return score <= 1 ? score * 100 : score;
  }

  kindLabel(c: CandidateView): string {
    if (c.kind === 'finetuned') {
      return 'Fine-tuned';
    }
    if (c.kind === 'api') {
      return 'API';
    }
    return 'Referência';
  }

  circuitLabel(state: string): string {
    switch (state) {
      case 'open':
        return 'Aberto';
      case 'half_open':
        return 'Semi-aberto';
      default:
        return 'Fechado';
    }
  }

  deltaScore(target: CandidateView): number {
    const active = this.activeCandidate();
    if (!active) {
      return 0;
    }
    return this.scoreDisplay(target.composite_score) - this.scoreDisplay(active.composite_score);
  }

  deltaLatency(target: CandidateView): number | null {
    const active = this.activeCandidate();
    if (
      !active ||
      active.metrics.latency_p95_s === null ||
      target.metrics.latency_p95_s === null
    ) {
      return null;
    }
    return target.metrics.latency_p95_s - active.metrics.latency_p95_s;
  }

  deltaCost(target: CandidateView): number | null {
    const active = this.activeCandidate();
    if (
      !active ||
      active.metrics.cost_per_1k_usd === null ||
      target.metrics.cost_per_1k_usd === null
    ) {
      return null;
    }
    return target.metrics.cost_per_1k_usd - active.metrics.cost_per_1k_usd;
  }

  private showToast(msg: string): void {
    this.toastMessage.set(msg);
    if (this.toastTimerId !== null) {
      clearTimeout(this.toastTimerId);
    }
    this.toastTimerId = setTimeout(() => {
      this.toastMessage.set(null);
    }, 5000);
  }

  private clearPollTimer(): void {
    if (this.pollTimerId !== null) {
      clearTimeout(this.pollTimerId);
      this.pollTimerId = null;
    }
  }

  private clearTimers(): void {
    this.clearPollTimer();
    if (this.toastTimerId !== null) {
      clearTimeout(this.toastTimerId);
      this.toastTimerId = null;
    }
  }
}
