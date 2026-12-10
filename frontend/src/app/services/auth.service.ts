import { Injectable, computed, inject, signal } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { Observable, catchError, finalize, map, of, tap } from 'rxjs';
import { environment } from '../../environments/environment';
import { ApiEnvelope, AuthUser, UserRole } from '../models/assistant.models';

@Injectable({
  providedIn: 'root'
})
export class AuthService {
  private readonly http = inject(HttpClient);
  private readonly authUrl = `${environment.secureApiUrl}/auth`;

  private readonly _user = signal<AuthUser | null>(null);
  private readonly _sessionChecked = signal<boolean>(false);

  readonly user = this._user.asReadonly();
  readonly isAuthenticated = computed(() => this._user() !== null);

  login(username: string, password: string): Observable<ApiEnvelope<AuthUser>> {
    return this.http
      .post<ApiEnvelope<AuthUser>>(`${this.authUrl}/login`, { username, password })
      .pipe(
        tap((res) => {
          this._user.set(res.data);
          this._sessionChecked.set(true);
        })
      );
  }

  me(): Observable<ApiEnvelope<AuthUser>> {
    return this.http.get<ApiEnvelope<AuthUser>>(`${this.authUrl}/me`).pipe(
      tap((res) => {
        this._user.set(res.data);
        this._sessionChecked.set(true);
      })
    );
  }

  ensureSession(): Observable<AuthUser | null> {
    if (this._sessionChecked() && this._user() !== null) {
      return of(this._user());
    }

    return this.me().pipe(
      map((res) => res.data),
      catchError(() => {
        this._user.set(null);
        this._sessionChecked.set(true);
        return of(null);
      })
    );
  }

  logout(): Observable<ApiEnvelope<{ logged_out: boolean }>> {
    return this.http
      .post<ApiEnvelope<{ logged_out: boolean }>>(`${this.authUrl}/logout`, {})
      .pipe(
        catchError(() =>
          of({
            data: { logged_out: true },
            meta: { timestamp: new Date().toISOString(), trace_id: 'local-logout' }
          })
        ),
        finalize(() => {
          this._user.set(null);
          this._sessionChecked.set(true);
        })
      );
  }

  hasRole(...roles: UserRole[]): boolean {
    const current = this._user();
    if (!current) {
      return false;
    }
    return roles.includes(current.role);
  }
}
