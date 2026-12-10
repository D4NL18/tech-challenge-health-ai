import { Routes } from '@angular/router';
import { AnamnesisComponent } from './pages/anamnesis/anamnesis.component';
import { AdminLoginComponent } from './pages/admin-login/admin-login.component';
import { AdminDashboardComponent } from './pages/admin-dashboard/admin-dashboard.component';
import { MedicalRoutesComponent } from './pages/medical-routes/medical-routes.component';
import { MedicalAssistantComponent } from './pages/medical-assistant/medical-assistant.component';
import { authGuard } from './guards/auth.guard';

export const routes: Routes = [
  { path: '', component: AnamnesisComponent },
  { path: 'dashboard', redirectTo: '', pathMatch: 'full' },
  { path: 'routes', component: MedicalRoutesComponent },
  {
    path: 'assistant',
    component: MedicalAssistantComponent,
    canActivate: [authGuard],
    data: { roles: ['MEDICO', 'ADMIN'] }
  },
  { path: 'admin/login', component: AdminLoginComponent },
  {
    path: 'admin/dashboard',
    component: AdminDashboardComponent,
    canActivate: [authGuard],
    data: { roles: ['ADMIN'] }
  },
  { path: 'admin', redirectTo: 'admin/dashboard', pathMatch: 'full' }
];
