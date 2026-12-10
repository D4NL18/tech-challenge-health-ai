import { inject } from '@angular/core';
import { CanActivateFn, Router } from '@angular/router';
import { map } from 'rxjs';
import { AuthService } from '../services/auth.service';
import { UserRole } from '../models/assistant.models';

export const authGuard: CanActivateFn = (route, state) => {
  const authService = inject(AuthService);
  const router = inject(Router);
  const requiredRoles = (route.data?.['roles'] as UserRole[] | undefined) ?? [];

  return authService.ensureSession().pipe(
    map((user) => {
      if (!user) {
        return router.createUrlTree(['/admin/login'], {
          queryParams: { returnUrl: state.url }
        });
      }

      if (requiredRoles.length > 0 && !requiredRoles.includes(user.role)) {
        return router.parseUrl(user.role === 'MEDICO' ? '/assistant' : '/admin/dashboard');
      }

      return true;
    })
  );
};
