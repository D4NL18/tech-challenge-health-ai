import { Component, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router } from '@angular/router';
import { HttpErrorResponse } from '@angular/common/http';
import { AuthService } from '../../services/auth.service';
import { ApiErrorPayload } from '../../models/assistant.models';

@Component({
  selector: 'app-admin-login',
  standalone: true,
  imports: [CommonModule, FormsModule],
  templateUrl: './admin-login.component.html',
  styleUrls: ['./admin-login.component.scss']
})
export class AdminLoginComponent {
  private readonly authService = inject(AuthService);
  private readonly router = inject(Router);
  private readonly route = inject(ActivatedRoute);

  username = '';
  password = '';
  errorMessage = '';
  isLoading = false;

  onSubmit(event: Event): void {
    event.preventDefault();
    if (!this.username.trim() || !this.password) {
      this.errorMessage = 'Informe usuário e senha para continuar.';
      return;
    }

    this.isLoading = true;
    this.errorMessage = '';

    this.authService.login(this.username.trim(), this.password).subscribe({
      next: (res) => {
        this.isLoading = false;
        const returnUrl = this.route.snapshot.queryParamMap.get('returnUrl');
        if (returnUrl && returnUrl.startsWith('/') && !returnUrl.startsWith('//')) {
          this.router.navigateByUrl(returnUrl);
          return;
        }
        const destination = res.data.role === 'MEDICO' ? '/assistant' : '/admin/dashboard';
        this.router.navigate([destination]);
      },
      error: (err: HttpErrorResponse) => {
        this.isLoading = false;
        const payload = err.error as Partial<ApiErrorPayload> & { detail?: string };
        this.errorMessage =
          payload?.error || payload?.detail || 'Usuário ou senha incorretos.';
      }
    });
  }
}
