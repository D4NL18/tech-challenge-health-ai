import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';
import { RefusalReason } from '../../../models/assistant.models';

export type GuardrailBadgeVariant =
  | 'requires-validation'
  | 'grounded'
  | 'no-evidence'
  | 'refused'
  | 'provider-blocked';

@Component({
  selector: 'app-guardrail-badge',
  standalone: true,
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <span class="guardrail-badge" [class]="'guardrail-badge--' + variant()">
      @switch (variant()) {
        @case ('requires-validation') {
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>
            <line x1="12" y1="8" x2="12" y2="12"/>
            <line x1="12" y1="16" x2="12.01" y2="16"/>
          </svg>
        }
        @case ('grounded') {
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <circle cx="12" cy="12" r="10"/>
            <polyline points="9 12 11.5 14.5 16 9.5"/>
          </svg>
        }
        @case ('no-evidence') {
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
            <polyline points="14 2 14 8 20 8"/>
            <path d="M9.09 13a3 3 0 0 1 5.83 1c0 2-3 2-3 3"/>
            <line x1="12" y1="19" x2="12.01" y2="19"/>
          </svg>
        }
        @default {
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>
            <line x1="12" y1="9" x2="12" y2="13"/>
            <line x1="12" y1="17" x2="12.01" y2="17"/>
          </svg>
        }
      }
      <span>{{ label() }}</span>
    </span>
  `,
  styles: [`
    .guardrail-badge {
      display: inline-flex;
      align-items: center;
      gap: var(--space-2xs);
      height: 22px;
      padding: 0 var(--space-xs);
      border-radius: var(--radius-xs);
      font-family: var(--font-body);
      font-size: var(--text-xs);
      font-weight: 600;
      line-height: 1;
      white-space: nowrap;
    }

    .guardrail-badge--requires-validation {
      background-color: var(--color-risk-mid-soft);
      color: var(--color-risk-mid);
      border: 1px solid var(--color-risk-mid);
    }

    .guardrail-badge--grounded {
      background-color: var(--color-risk-low-soft);
      color: var(--color-risk-low);
      border: 1px solid var(--color-risk-low);
    }

    .guardrail-badge--no-evidence {
      background-color: var(--color-paper-2);
      color: var(--color-muted);
      border: var(--border-control);
    }

    .guardrail-badge--refused,
    .guardrail-badge--provider-blocked {
      background-color: var(--color-risk-high-soft);
      color: var(--color-risk-high);
      border: 1px solid var(--color-risk-high);
    }
  `]
})
export class GuardrailBadgeComponent {
  readonly requiresValidation = input<boolean>(true);
  readonly refusalReason = input<RefusalReason>(null);
  readonly hasCitations = input<boolean>(false);

  readonly variant = computed<GuardrailBadgeVariant>(() => {
    const reason = this.refusalReason();
    if (reason === 'PROVIDER_BLOCKED') {
      return 'provider-blocked';
    }
    if (reason === 'NO_SOURCE') {
      return 'no-evidence';
    }
    if (reason !== null) {
      return 'refused';
    }
    if (this.requiresValidation()) {
      return 'requires-validation';
    }
    return this.hasCitations() ? 'grounded' : 'requires-validation';
  });

  readonly label = computed<string>(() => {
    switch (this.variant()) {
      case 'provider-blocked':
        return 'Bloqueado pelo provedor';
      case 'no-evidence':
        return 'Sem base suficiente';
      case 'refused':
        return 'Recusado pelo guardrail';
      case 'grounded':
        return 'Protocolo verificado';
      default:
        return 'Requer validação médica';
    }
  });
}
