import {
  ChangeDetectionStrategy,
  Component,
  HostListener,
  input,
  output,
  signal
} from '@angular/core';
import { FormsModule } from '@angular/forms';
import {
  DecisionPayload,
  EDUCATIONAL_NOTICE_DEFAULT,
  FlowStatus
} from '../../../models/assistant.models';
import { GuardrailBadgeComponent } from '../guardrail-badge/guardrail-badge.component';

@Component({
  selector: 'app-approval-dialog',
  standalone: true,
  imports: [FormsModule, GuardrailBadgeComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (open() && flow()) {
      <div class="modal-backdrop" (click)="onBackdropClick()">
        <div
          class="modal-dialog approval-dialog"
          role="dialog"
          aria-modal="true"
          aria-labelledby="approval-dialog-title"
          (click)="$event.stopPropagation()"
        >
          <header class="approval-dialog__header">
            <h2 id="approval-dialog-title" class="approval-dialog__title">
              Validação de Conduta Clínica
            </h2>
            <button
              type="button"
              class="approval-dialog__close"
              aria-label="Fechar diálogo"
              [disabled]="submitting()"
              (click)="close.emit()"
            >
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <line x1="18" y1="6" x2="6" y2="18"/>
                <line x1="6" y1="6" x2="18" y2="18"/>
              </svg>
            </button>
          </header>

          <div class="approval-dialog__body">
            <div class="approval-dialog__meta">
              <span class="approval-dialog__patient">{{ flow()!.patient_code }}</span>
              <app-guardrail-badge
                [requiresValidation]="flow()!.suggestion?.requires_human_validation ?? true"
                [refusalReason]="flow()!.suggestion?.refusal_reason ?? null"
                [hasCitations]="(flow()!.suggestion?.citations?.length ?? 0) > 0"
              />
            </div>

            <div class="approval-dialog__summary">
              <div class="text-label">Sugestão do fluxo</div>
              <p class="approval-dialog__suggestion">
                {{ flow()!.suggestion?.answer || 'Sem sugestão textual registrada.' }}
              </p>
            </div>

            <div class="approval-dialog__notice" role="note" aria-label="Aviso educacional">
              {{ flow()!.educational_notice || defaultNotice }}
            </div>

            <div class="form-field">
              <label for="approval-comment" class="field-label">
                <span>Observação clínica</span>
                <span class="field-unit">{{ comment().length }} / 500</span>
              </label>
              <textarea
                id="approval-comment"
                class="input-control"
                [class.has-error]="!!validationError()"
                rows="3"
                maxlength="500"
                [ngModel]="comment()"
                (ngModelChange)="onCommentChange($event)"
                placeholder="Justificativa clínica (opcional ao aprovar; obrigatória ao rejeitar)."
                [disabled]="submitting()"
              ></textarea>
              <div class="field-helper" [class.error-text]="!!validationError()">
                {{ validationError() || 'Registrada na trilha de auditoria junto ao seu usuário.' }}
              </div>
            </div>

            @if (errorMessage()) {
              <div class="approval-dialog__error" role="alert">
                {{ errorMessage() }}
              </div>
            }
          </div>

          <footer class="approval-dialog__footer">
            <button
              type="button"
              class="btn btn-ghost"
              [disabled]="submitting()"
              (click)="close.emit()"
            >
              Cancelar
            </button>
            <button
              type="button"
              class="btn btn-danger"
              [disabled]="submitting()"
              [class.btn-loading]="submitting() && pendingDecision() === 'REJEITADA'"
              (click)="submit('REJEITADA')"
            >
              Rejeitar conduta
            </button>
            <button
              type="button"
              class="btn btn-primary"
              [disabled]="submitting()"
              [class.btn-loading]="submitting() && pendingDecision() === 'APROVADA'"
              (click)="submit('APROVADA')"
            >
              Aprovar conduta
            </button>
          </footer>
        </div>
      </div>
    }
  `,
  styles: [`
    .approval-dialog {
      width: 100%;
      max-width: 480px;
      padding: var(--space-lg);
      display: flex;
      flex-direction: column;
      gap: var(--space-md);
    }

    .approval-dialog__header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: var(--space-sm);
      padding-bottom: var(--space-sm);
      border-bottom: var(--border-hairline);
    }

    .approval-dialog__title {
      font-family: var(--font-display);
      font-size: var(--text-xl);
      margin: 0;
    }

    .approval-dialog__close {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 36px;
      height: 36px;
      border-radius: var(--radius-sm);
      border: 1px solid transparent;
      background: transparent;
      color: var(--color-muted);
      cursor: pointer;
    }

    .approval-dialog__close:hover:not(:disabled) {
      background-color: var(--color-paper-2);
      color: var(--color-ink);
    }

    .approval-dialog__close:focus-visible {
      outline: 2px solid var(--color-focus);
      outline-offset: 2px;
    }

    .approval-dialog__body {
      display: flex;
      flex-direction: column;
      gap: var(--space-md);
    }

    .approval-dialog__meta {
      display: flex;
      align-items: center;
      gap: var(--space-xs);
      flex-wrap: wrap;
    }

    .approval-dialog__patient {
      font-family: var(--font-mono);
      font-size: var(--text-xs);
      font-weight: 600;
      padding: 2px var(--space-xs);
      background-color: var(--color-paper-2);
      border: var(--border-hairline);
      border-radius: var(--radius-xs);
      color: var(--color-ink);
    }

    .approval-dialog__summary {
      background-color: var(--color-paper);
      border: var(--border-hairline);
      border-radius: var(--radius-sm);
      padding: var(--space-sm) var(--space-md);
    }

    .approval-dialog__suggestion {
      font-family: var(--font-display);
      font-size: var(--text-md);
      line-height: var(--lh-read);
      color: var(--color-ink-2);
      margin: var(--space-xs) 0 0 0;
      max-height: 160px;
      overflow-y: auto;
    }

    .approval-dialog__notice {
      font-size: var(--text-xs);
      color: var(--color-muted);
      padding-top: var(--space-xs);
      border-top: var(--border-hairline);
    }

    .approval-dialog__error {
      background-color: var(--color-risk-high-soft);
      border-top: 2px solid var(--color-risk-high);
      color: var(--color-risk-high);
      padding: var(--space-xs) var(--space-sm);
      font-size: var(--text-sm);
      border-radius: var(--radius-xs);
    }

    .approval-dialog__footer {
      display: flex;
      justify-content: flex-end;
      gap: var(--space-xs);
      padding-top: var(--space-sm);
      border-top: var(--border-hairline);
      flex-wrap: wrap;
    }

    @media (max-width: 480px) {
      .approval-dialog__footer {
        flex-direction: column-reverse;
      }

      .approval-dialog__footer .btn {
        width: 100%;
      }
    }
  `]
})
export class ApprovalDialogComponent {
  readonly defaultNotice = EDUCATIONAL_NOTICE_DEFAULT;

  readonly open = input<boolean>(false);
  readonly flow = input<FlowStatus | null>(null);
  readonly submitting = input<boolean>(false);
  readonly errorMessage = input<string | null>(null);

  readonly close = output<void>();
  readonly confirm = output<DecisionPayload>();

  readonly comment = signal<string>('');
  readonly validationError = signal<string | null>(null);
  readonly pendingDecision = signal<'APROVADA' | 'REJEITADA' | null>(null);

  @HostListener('document:keydown.escape')
  onEscape(): void {
    if (this.open() && !this.submitting()) {
      this.close.emit();
    }
  }

  onBackdropClick(): void {
    if (!this.submitting()) {
      this.close.emit();
    }
  }

  onCommentChange(value: string): void {
    this.comment.set(value);
    if (this.validationError()) {
      this.validationError.set(null);
    }
  }

  submit(decision: 'APROVADA' | 'REJEITADA'): void {
    const trimmed = this.comment().trim();
    if (decision === 'REJEITADA' && trimmed.length === 0) {
      this.validationError.set('Informe uma observação clínica ao rejeitar a conduta.');
      return;
    }
    this.pendingDecision.set(decision);
    this.confirm.emit({
      decision,
      comment: trimmed.length > 0 ? trimmed : null
    });
  }
}
