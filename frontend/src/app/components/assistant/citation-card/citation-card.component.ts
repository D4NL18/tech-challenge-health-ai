import { ChangeDetectionStrategy, Component, input, signal } from '@angular/core';
import { DecimalPipe } from '@angular/common';
import { Citation } from '../../../models/assistant.models';

@Component({
  selector: 'app-citation-card',
  standalone: true,
  imports: [DecimalPipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <article class="citation-card">
      <div class="citation-card__header">
        <div class="citation-card__title-group">
          <span class="citation-card__index">[{{ index() }}]</span>
          <span class="citation-card__doc">{{ citation().document }}</span>
        </div>
        <div class="citation-card__meta">
          @if (citation().section) {
            <span>{{ citation().section }}</span>
          }
          @if (citation().page !== null) {
            <span>p. {{ citation().page }}</span>
          }
          <span class="citation-card__score">score {{ citation().score | number:'1.2-2' }}</span>
        </div>
      </div>

      <p class="citation-card__excerpt" [class.citation-card__excerpt--expanded]="expanded()">
        {{ citation().excerpt }}
      </p>

      @if (citation().excerpt.length > 140) {
        <button
          type="button"
          class="citation-card__toggle"
          [attr.aria-expanded]="expanded()"
          (click)="toggle()"
        >
          {{ expanded() ? 'Recolher' : 'Ver trecho' }}
        </button>
      }
    </article>
  `,
  styles: [`
    .citation-card {
      background-color: var(--color-paper);
      border: var(--border-hairline);
      border-radius: var(--radius-xs);
      padding: var(--space-sm) var(--space-md);
      transition: background-color var(--dur-short) var(--ease-out);
    }

    .citation-card:hover {
      background-color: var(--color-paper-2);
    }

    .citation-card__header {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: var(--space-sm);
      flex-wrap: wrap;
      margin-bottom: var(--space-2xs);
    }

    .citation-card__title-group {
      display: inline-flex;
      align-items: baseline;
      gap: var(--space-xs);
      min-width: 0;
    }

    .citation-card__index {
      font-family: var(--font-mono);
      font-size: var(--text-xs);
      font-weight: 600;
      color: var(--color-accent);
      font-variant-numeric: tabular-nums;
    }

    .citation-card__doc {
      font-family: var(--font-body);
      font-size: var(--text-sm);
      font-weight: 600;
      color: var(--color-ink);
      overflow-wrap: anywhere;
    }

    .citation-card__meta {
      display: inline-flex;
      align-items: center;
      gap: var(--space-xs);
      font-family: var(--font-mono);
      font-size: var(--text-xs);
      color: var(--color-muted);
      font-variant-numeric: tabular-nums;
    }

    .citation-card__score {
      color: var(--color-ink-2);
      font-weight: 500;
    }

    .citation-card__excerpt {
      font-family: var(--font-body);
      font-size: var(--text-sm);
      color: var(--color-ink-2);
      line-height: var(--lh-body);
      margin: 0;
      display: -webkit-box;
      -webkit-line-clamp: 3;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }

    .citation-card__excerpt--expanded {
      display: block;
      -webkit-line-clamp: unset;
    }

    .citation-card__toggle {
      margin-top: var(--space-2xs);
      padding: var(--space-3xs) 0;
      background: transparent;
      border: none;
      color: var(--color-accent);
      font-family: var(--font-body);
      font-size: var(--text-xs);
      font-weight: 600;
      cursor: pointer;
      text-decoration: underline;
      text-underline-offset: 3px;
    }

    .citation-card__toggle:hover {
      color: var(--color-accent-hover);
    }

    .citation-card__toggle:focus-visible {
      outline: 2px solid var(--color-focus);
      outline-offset: 2px;
    }
  `]
})
export class CitationCardComponent {
  readonly citation = input.required<Citation>();
  readonly index = input<number>(1);
  readonly expanded = signal<boolean>(false);

  toggle(): void {
    this.expanded.update((v) => !v);
  }
}
