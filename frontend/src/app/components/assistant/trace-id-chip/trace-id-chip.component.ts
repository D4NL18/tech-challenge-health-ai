import { ChangeDetectionStrategy, Component, computed, input, signal } from '@angular/core';

@Component({
  selector: 'app-trace-id-chip',
  standalone: true,
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <button
      type="button"
      class="trace-chip"
      [title]="'Trace ID completo: ' + traceId()"
      [attr.aria-label]="'Copiar Trace ID ' + traceId()"
      (click)="copyTraceId()"
    >
      <span class="trace-chip__text">trace: {{ shortId() }}</span>
      @if (copied()) {
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class="trace-chip__icon--ok" aria-hidden="true">
          <polyline points="20 6 9 17 4 12"/>
        </svg>
      } @else {
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <rect x="9" y="9" width="13" height="13" rx="2" ry="2"/>
          <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>
        </svg>
      }
      <span class="sr-only" aria-live="polite">{{ copied() ? 'Trace ID copiado' : '' }}</span>
    </button>
  `,
  styles: [`
    .trace-chip {
      display: inline-flex;
      align-items: center;
      gap: var(--space-2xs);
      height: 24px;
      padding: 0 var(--space-xs);
      border-radius: var(--radius-xs);
      border: var(--border-hairline);
      background-color: var(--color-paper);
      color: var(--color-muted);
      font-family: var(--font-mono);
      font-size: var(--text-xs);
      font-variant-numeric: tabular-nums;
      cursor: pointer;
      transition: background-color var(--dur-micro) var(--ease-out),
                  border-color var(--dur-micro) var(--ease-out),
                  box-shadow var(--dur-micro) var(--ease-out),
                  transform var(--dur-micro) var(--ease-snap);
    }

    .trace-chip:hover {
      background-color: var(--color-paper-2);
      border-color: var(--color-rule-strong);
      color: var(--color-ink);
      box-shadow: var(--shadow-1);
    }

    .trace-chip:active {
      transform: translateY(1px);
    }

    .trace-chip:focus-visible {
      outline: 2px solid var(--color-focus);
      outline-offset: 2px;
      transition: none;
    }

    .trace-chip__icon--ok {
      color: var(--color-risk-low);
    }

    .sr-only {
      position: absolute;
      width: 1px;
      height: 1px;
      padding: 0;
      margin: -1px;
      overflow: hidden;
      clip: rect(0, 0, 0, 0);
      white-space: nowrap;
      border: 0;
    }
  `]
})
export class TraceIdChipComponent {
  readonly traceId = input.required<string>();
  readonly copied = signal<boolean>(false);

  readonly shortId = computed<string>(() => {
    const id = this.traceId() || '';
    return id.length > 12 ? id.slice(0, 12) : id;
  });

  copyTraceId(): void {
    const id = this.traceId();
    if (!id) {
      return;
    }
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(id).catch(() => undefined);
    }
    this.copied.set(true);
    setTimeout(() => this.copied.set(false), 1600);
  }
}
