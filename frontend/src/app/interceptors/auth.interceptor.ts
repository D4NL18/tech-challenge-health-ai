import { HttpInterceptorFn } from '@angular/common/http';
import { environment } from '../../environments/environment';

export const authInterceptor: HttpInterceptorFn = (req, next) => {
  const isSecureApi =
    req.url.startsWith('/api') || req.url.startsWith(environment.secureApiUrl);

  if (!isSecureApi) {
    return next(req);
  }

  const clonedReq = req.clone({
    withCredentials: true,
    setHeaders: {
      'X-Requested-With': 'XMLHttpRequest'
    }
  });

  return next(clonedReq);
};
