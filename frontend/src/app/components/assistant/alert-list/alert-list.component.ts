import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';
import { DatePipe } from '@angular/common';
import { AlertSeverity, ClinicalAlert } from '../../../models/assistant.models';

@Component({
  selector: 'app-alert-list',
  standalone: true,
  imports: [DatePipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="alert-list" aria-live="polite">
      @if (loading()) {
        <div class="alert-list__skeletons" aria-label="Carregando alertas clínicos">
          @for (item of skeletonRows; track item) {
            <div class="alert-list__skeleton-row">
              <div class="skeleton-box" style="width: 72px; height: 20px;"></div>
              <div class="skeleton-box" style="width: 65%; height: 16px;"></div>
              <div class="skeleton-box" style="width: 90%; height: 14px;"></div>
            </div>
          }
        </div>
      } @else if (errorMessage()) {
        <div class="alert-list__error" role="alert">
          <p class="alert-list__error-text">{{ errorMessage() }}</p>
          <button type="button" class="btn btn-secondary btn-compact" (click)="retry.emit()">
            Tentar novamente
          </button>
        </div>
      } @else if (alerts().length === 0) {
        <div class="alert-list__empty">
          <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <circle cx="12" cy="12" r="10"/>
            <polyline points="9 12 11.5 14.5 16 9.5"/>
          </svg>
          <h3>Nenhum alerta pendente</h3>
          <p>Novos alertas clínicos de protocolos aparecerão nesta lista quando identificados.</p>
        </div>
      } @else {
        <ul class="alert-list__items">
          @for (alert of alerts(); track alert.alert_id) {
            <li class="alert-list__item">
              <div class="alert-list__row-top">
                <div class="alert-list__badges">
                  <span class="badge" [class]="severityClass(alert.severity)">
                    {{ severityLabel(alert.severity) }}
                  </span>
                  <span class="alert-list__patient">{{ alert.patient_code }}</span>
                  <span class="alert-list__rule">{{ alert.rule_code }}</span>
                </div>
                <time class="alert-list__time">{{ alert.created_at | date:'dd/MM HH:mm' }}</time>
              </div>
              <p class="alert-list__title">{{ alert.title }}</p>
              <p class="alert-list__desc">{{ alert.description }}</p>
              <div class="alert-list__actions">
                <button
                  type="button"
                  class="alert-list__link"
                  (click)="openFlow.emit(alert)"
                >
                  Abrir fluxo
                </button>
              </div>
            </li>
          }
        </ul>

        <footer class="alert-list__pagination">
          <span class="alert-list__range">
            Mostrando {{ rangeStart() }}–{{ rangeEnd() }} de {{ total() }}
          </span>
          <div class="alert-list__page-btns">
            <button
              type="button"
              class="btn btn-secondary btn-compact"
              [disabled]="offset() === 0"
              (click)="pageChange.emit(Math.max(0, offset() - limit()))"
            >
              Anterior
            </button>
            <button
              type="button"
              class="btn btn-secondary btn-compact"
              [disabled]="offset() + limit() >= total()"
              (click)="pageChange.emit(offset() + limit())"
            >
              Próxima
            </button>
          </div>
        </footer>
      }
    </div>
  `,
  styles: [`
    .alert-list {
      background-color: var(--color-surface);
      border: var(--border-hairline);
      border-radius: var(--radius-sm);
    }

    .alert-list__skeletons {
      padding: var(--space-md);
      display: flex;
      flex-direction: column;
      gap: var(--space-md);
    }

    .alert-list__skeleton-row {
      display: flex;
      flex-direction: column;
      gap: var(--space-xs);
      padding-bottom: var(--space-sm);
      border-bottom: var(--border-hairline);
    }

    .alert-list__error {
      padding: var(--space-md);
      background-color: var(--color-risk-high-soft);
      border-top: 2px solid var(--color-risk-high);
      display: flex;
      flex-direction: column;
      gap: var(--space-sm);
      align-items: flex-start;
    }

    .alert-list__error-text {
      color: var(--color-risk-high);
      font-size: var(--text-sm);
      margin: 0;
    }

    .alert-list__empty {
      padding: var(--space-xl) var(--space-lg);
      text-align: center;
      color: var(--color-neutral);
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: var(--space-xs);
    }

    .alert-list__empty h3 {
      font-size: var(--text-xl);
      color: var(--color-ink);
      margin: 0;
    }

    .alert-list__empty p {
      font-size: var(--text-sm);
      color: var(--color-muted);
      margin: 0;
      max-width: 36ch;
    }

    .alert-list__items {
      list-style: none;
      margin: 0;
      padding: 0;
    }

    .alert-list__item {
      padding: var(--space-md);
      border-bottom: var(--border-hairline);
      transition: background-color var(--dur-short) var(--ease-out);
    }

    .alert-list__item:last-child {
      border-bottom: none;
    }

    .alert-list__item:hover {
      background-color: var(--color-paper);
    }

    .alert-list__row-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: var(--space-xs);
      flex-wrap: wrap;
      margin-bottom: var(--space-2xs);
    }

    .alert-list__badges {
      display: inline-flex;
      align-items: center;
      gap: var(--space-xs);
      flex-wrap: wrap;
    }

    .alert-list__patient {
      font-family: var(--font-mono);
      font-size: var(--text-xs);
      font-weight: 600;
      color: var(--color-ink);
      padding: 2px var(--space-xs);
      background-color: var(--color-paper-2);
      border: var(--border-hairline);
      border-radius: var(--radius-xs);
    }

    .alert-list__rule {
      font-family: var(--font-mono);
      font-size: var(--text-xs);
      color: var(--color-muted);
    }

    .alert-list__time {
      font-family: var(--font-mono);
      font-size: var(--text-xs);
      color: var(--color-muted);
      font-variant-numeric: tabular-nums;
    }

    .alert-list__title {
      font-size: var(--text-sm);
      font-weight: 600;
      color: var(--color-ink);
      margin: 0 0 var(--space-3xs) 0;
    }

    .alert-list__desc {
      font-size: var(--text-sm);
      color: var(--color-ink-2);
      margin: 0 0 var(--space-xs) 0;
    }

    .alert-list__actions {
      display: flex;
      justify-content: flex-end;
    }

    .alert-list__link {
      background: transparent;
      border: none;
      padding: var(--space-2xs) 0;
      color: var(--color-accent);
      font-family: var(--font-body);
      font-size: var(--text-sm);
      font-weight: 600;
      text-decoration: underline;
      text-underline-offset: 3px;
      cursor: pointer;
    }

    .alert-list__link:hover {
      color: var(--color-accent-hover);
    }

    .alert-list__link:focus-visible {
      outline: 2px solid var(--color-focus);
      outline-offset: 2px;
    }

    .alert-list__pagination {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: var(--space-sm);
      padding: var(--space-sm) var(--space-md);
      border-top: var(--border-hairline);
      background-color: var(--color-paper);
      flex-wrap: wrap;
    }

    .alert-list__range {
      font-family: var(--font-mono);
      font-size: var(--text-xs);
      color: var(--color-muted);
      font-variant-numeric: tabular-nums;
    }

    .alert-list__page-btns {
      display: inline-flex;
      gap: var(--space-xs);
    }
  `]
})
export class AlertListComponent {
  readonly Math = Math;
  readonly skeletonRows = [1, 2, 3];

  readonly alerts = input<ClinicalAlert[]>([]);
  readonly total = input<number>(0);
  readonly limit = input<number>(20);
  readonly offset = input<number>(0);
  readonly loading = input<boolean>(false);
  readonly errorMessage = input<string | null>(null);

  readonly pageChange = output<number>();
  readonly openFlow = output<ClinicalAlert>();
  readonly retry = output<void>();

  readonly rangeStart = computed<number>(() =>
    this.total() === 0 ? 0 : this.offset() + 1
  );

  readonly rangeEnd = computed<number>(() =>
    Math.min(this.offset() + this.alerts().length, this.total())
  );

  severityClass(severity: AlertSeverity): string {
    switch (severity) {
      case 'HIGH':
        return 'badge-risk-high';
      case 'MEDIUM':
        return 'badge-risk-mid';
      default:
        return 'badge-risk-low';
    }
  }

  severityLabel(severity: AlertSeverity): string {
    switch (severity) {
      case 'HIGH':
        return 'Alto';
      case 'MEDIUM':
        return 'Moderado';
      default:
        return 'Baixo';
    }
  }
}
