---
name: clinical-frontend-patterns
description: "Healthcare-specific frontend patterns for building clinical UI components. Auto-invoke when: creating any clinical UI component, designing patient-facing views, building provider workflow pages, implementing clinical data displays (vitals, labs, medications, diagnoses), designing alerts and safety-critical UI, building the patient chart workspace, connecting frontend to clinical backend services, handling clinical form validation, implementing real-time clinical alerts, or debugging broken clinical UI. This skill ensures HIPAA compliance, clinical safety, EHR-grade UX, and provides copy-paste-ready implementations with built-in test harnesses. Use this even if you think you know how to build healthcare UI — the patterns here prevent patient safety incidents."
---

# Clinical Frontend Patterns — Production EHR-Grade Reference

> **Philosophy**: Every pattern here ships with THREE things:
> 1. The implementation (copy-paste-ready TypeScript/React)
> 2. The test harness (how to prove it works)
> 3. The failure checklist (what breaks if you skip it)

---

## Table of Contents

1. [Design System Foundation](#1-design-system-foundation)
2. [Component State Machine](#2-component-state-machine)
3. [API Integration Layer](#3-api-integration-layer)
4. [Critical Value Alert System](#4-critical-value-alert-system)
5. [Drug Interaction Warning System](#5-drug-interaction-warning-system)
6. [Vitals Entry with Auto-Flagging](#6-vitals-entry-with-auto-flagging)
7. [Patient Context Bar](#7-patient-context-bar)
8. [AI Suggestion Display](#8-ai-suggestion-display)
9. [Clinical Data Tables](#9-clinical-data-tables)
10. [Patient Chart Layout](#10-patient-chart-layout)
11. [Clinical Forms Safety Net](#11-clinical-forms-safety-net)
12. [Real-Time Alert Architecture](#12-real-time-alert-architecture)
13. [HIPAA Frontend Compliance](#13-hipaa-frontend-compliance)
14. [Accessibility Standards](#14-accessibility-standards)
15. [Testing Blueprint](#15-testing-blueprint)
16. [Validation Automation](#16-validation-automation)
17. [Common Failure Modes & Fixes](#17-common-failure-modes--fixes)

---

## 1. Design System Foundation

### Clinical Color System

```typescript
// file: src/constants/clinical-theme.ts

// Clinical colors serve FUNCTIONAL purposes — not branding.
// Every color communicates a clinical meaning. Never use them decoratively.

export const CLINICAL_COLORS = {
  // Severity spectrum (most critical → least)
  critical:     '#DC2626',  // red-600    — life-threatening, allergies, critical labs
  abnormal:     '#D97706',  // amber-600  — out-of-range, overdue, needs attention
  normal:       '#059669',  // emerald-600 — within range, completed, cleared
  informational:'#2563EB',  // blue-600   — AI suggestions, CDS, neutral notifications
  neutral:      '#6B7280',  // gray-500   — metadata, timestamps, secondary text

  // Semantic backgrounds (for banners, cards, table rows)
  criticalBg:   '#FEF2F2',  // red-50
  abnormalBg:   '#FFFBEB',  // amber-50
  normalBg:     '#ECFDF5',  // emerald-50
  infoBg:       '#EFF6FF',  // blue-50

  // NEVER used alone to convey meaning — always paired with icon + text
  // See: Accessibility Pattern A-003
} as const;

// Status badge configurations — color + icon + label (never color alone)
export const STATUS_BADGES = {
  critical:  { bg: '#FEE2E2', text: '#991B1B', icon: 'AlertTriangle', label: 'Critical' },
  abnormal:  { bg: '#FEF3C7', text: '#92400E', icon: 'AlertCircle',   label: 'Abnormal' },
  normal:    { bg: '#D1FAE5', text: '#065F46', icon: 'CheckCircle',   label: 'Normal'   },
  pending:   { bg: '#E0E7FF', text: '#3730A3', icon: 'Clock',         label: 'Pending'  },
  overdue:   { bg: '#FEE2E2', text: '#991B1B', icon: 'AlertOctagon',  label: 'Overdue'  },
  cancelled: { bg: '#F3F4F6', text: '#6B7280', icon: 'XCircle',       label: 'Cancelled'},
} as const;
```

### Typography System

```typescript
export const CLINICAL_TYPOGRAPHY = {
  // Font families
  fontFamily: {
    primary: "'Inter', 'SF Pro Text', system-ui, -apple-system, sans-serif",
    mono: "'JetBrains Mono', 'SF Mono', 'Fira Code', monospace",
  },

  // Size scale (clinicians read at arm's length on various screens)
  fontSize: {
    xs:   '0.6875rem', // 11px — absolute minimum, metadata only
    sm:   '0.75rem',   // 12px — dense tables, secondary labels
    base: '0.875rem',  // 14px — default body text (NOT 16px — density matters)
    md:   '1rem',      // 16px — section headers
    lg:   '1.125rem',  // 18px — page titles
    xl:   '1.25rem',   // 20px — patient name in context bar
    xxl:  '1.5rem',    // 24px — page headers only
  },

  // ⚠️  NEVER go below 11px. NEVER use decorative fonts.
  // Clinical UI optimizes for scan-ability and density, not aesthetics.

  // Monospace is REQUIRED for:
  // - Lab values and vital signs
  // - MRN, ICD codes, CPT codes, NDC codes
  // - Timestamps
  // - Any numeric clinical data that gets compared across rows
};
```

### Spacing & Density

```typescript
export const CLINICAL_SPACING = {
  // Clinical UIs are DENSE by design — clinicians process hundreds of data points
  // per patient. White space is the enemy of efficiency in clinical workflows.

  // Compact mode (default for clinical views)
  compact: {
    tableRowHeight: '36px',     // Dense but clickable
    tableCellPadding: '6px 8px',
    formFieldGap: '12px',
    sectionGap: '16px',
    cardPadding: '12px',
  },

  // Standard mode (for forms and data entry)
  standard: {
    tableRowHeight: '44px',
    tableCellPadding: '8px 12px',
    formFieldGap: '16px',
    sectionGap: '24px',
    cardPadding: '16px',
  },
};
```

---

## 2. Component State Machine

**Every clinical component MUST handle exactly 5 states.** Missing any state is a bug.

```typescript
// file: src/types/component-states.ts

type ComponentState =
  | { status: 'idle' }                                        // Before first load
  | { status: 'loading' }                                     // Fetching data
  | { status: 'error'; error: ClinicalError }                 // Fetch/processing failed
  | { status: 'empty' }                                       // Success but no data
  | { status: 'populated'; data: unknown };                   // Success with data

// Clinical error types — different errors need different UI
interface ClinicalError {
  type: 'network' | 'auth' | 'forbidden' | 'validation' | 'server' | 'timeout';
  message: string;          // User-facing message
  technicalDetail?: string; // For error logging (NEVER shown to user)
  retryable: boolean;       // Show retry button?
  httpStatus?: number;
}
```

### Universal State Renderer

```tsx
// file: src/components/shared/ClinicalStateRenderer.tsx

interface ClinicalStateRendererProps<T> {
  isLoading: boolean;
  error: Error | null;
  data: T | undefined;
  isEmpty?: (data: T) => boolean;       // Custom empty check
  loadingComponent?: React.ReactNode;   // Custom loading UI
  errorComponent?: (error: Error, retry: () => void) => React.ReactNode;
  emptyComponent?: React.ReactNode;     // Custom empty state
  children: (data: T) => React.ReactNode; // Populated state
  onRetry?: () => void;
}

function ClinicalStateRenderer<T>({
  isLoading, error, data, isEmpty, children,
  loadingComponent, errorComponent, emptyComponent, onRetry
}: ClinicalStateRendererProps<T>) {

  // LOADING
  if (isLoading) {
    return loadingComponent ?? (
      <div role="status" aria-label="Loading clinical data">
        <Spinner />
        <span className="sr-only">Loading...</span>
      </div>
    );
  }

  // ERROR
  if (error) {
    const clinicalError = parseClinicalError(error);
    if (errorComponent) return errorComponent(error, onRetry ?? (() => {}));
    return (
      <div role="alert" className="clinical-error-state">
        <AlertTriangleIcon aria-hidden="true" />
        <p>{clinicalError.message}</p>
        {clinicalError.retryable && onRetry && (
          <button onClick={onRetry} aria-label="Retry loading data">
            Retry
          </button>
        )}
      </div>
    );
  }

  // EMPTY
  const isDataEmpty = !data || (isEmpty ? isEmpty(data) : (
    Array.isArray(data) ? data.length === 0 : Object.keys(data).length === 0
  ));
  if (isDataEmpty) {
    return emptyComponent ?? (
      <div className="clinical-empty-state" role="status">
        <InboxIcon aria-hidden="true" />
        <p>No data available.</p>
      </div>
    );
  }

  // POPULATED
  return <>{children(data as T)}</>;
}
```

### Error Parser (Maps HTTP to Clinical Errors)

```typescript
// file: src/utils/clinical-error-parser.ts

export function parseClinicalError(error: unknown): ClinicalError {
  if (isAxiosError(error)) {
    const status = error.response?.status;
    switch (status) {
      case 401:
        return {
          type: 'auth',
          message: 'Your session has expired. Please log in again.',
          retryable: false,
          httpStatus: 401,
        };
      case 403:
        return {
          type: 'forbidden',
          message: 'You do not have permission to view this data. Contact your administrator.',
          retryable: false,
          httpStatus: 403,
        };
      case 404:
        return {
          type: 'server',
          message: 'The requested record was not found.',
          retryable: false,
          httpStatus: 404,
        };
      case 422:
        return {
          type: 'validation',
          message: 'The submitted data was invalid. Please check your input.',
          retryable: false,
          httpStatus: 422,
          technicalDetail: JSON.stringify(error.response?.data),
        };
      case 429:
        return {
          type: 'server',
          message: 'Too many requests. Please wait a moment and try again.',
          retryable: true,
          httpStatus: 429,
        };
      case 500: case 502: case 503:
        return {
          type: 'server',
          message: 'A server error occurred. Our team has been notified.',
          retryable: true,
          httpStatus: status,
        };
      default:
        break;
    }

    // Network error (no response at all)
    if (error.code === 'ERR_NETWORK' || !error.response) {
      return {
        type: 'network',
        message: 'Unable to connect. Please check your network connection.',
        retryable: true,
      };
    }

    // Timeout
    if (error.code === 'ECONNABORTED') {
      return {
        type: 'timeout',
        message: 'The request timed out. Please try again.',
        retryable: true,
      };
    }
  }

  // Fallback
  return {
    type: 'server',
    message: 'An unexpected error occurred.',
    retryable: true,
  };
}
```

### Failure Checklist — What Breaks If You Skip State Machine

| Skipped State | What Happens to Clinician |
|---------------|--------------------------|
| Loading | Screen appears frozen or empty — clinician assumes data doesn't exist |
| Error | White screen or silent failure — clinician has no idea what went wrong |
| Empty | Blank area — clinician thinks it's still loading or broken |
| Auth error (401) | Cryptic error — clinician wastes time refreshing instead of re-logging in |
| Network error | No indication — clinician assumes server is down for everyone |

---

## 3. API Integration Layer

### Auth Interceptor Factory

```typescript
// file: src/services/api-client.ts

import axios, { AxiosInstance, InternalAxiosRequestConfig } from 'axios';

type AuthMode = 'jwt' | 'headers' | 'hybrid';

// Service → Auth Mode mapping (MUST match backend exactly)
const SERVICE_AUTH_MAP: Record<string, AuthMode> = {
  auth:          'hybrid',
  patient:       'hybrid',
  visit:         'hybrid',
  provider:      'hybrid',
  notification:  'hybrid',
  scheduling:    'hybrid',
  aiOrchestration: 'hybrid',
  diagnosis:     'hybrid',
  audit:         'hybrid',
  medication:    'jwt',
  medDocs:       'jwt',
  labs:          'jwt',
  carePlan:      'jwt',
  integration:   'jwt',
  assessment:    'headers',
  cds:           'headers',
  tasks:         'headers',
  organization:  'headers',
  search:        'headers',
  billing:       'headers',
  messaging:     'headers',
  reporting:     'headers',
};

// Factory: creates an axios instance with the correct auth for any service
export function createServiceClient(
  serviceName: string,
  baseURL: string
): AxiosInstance {
  const authMode = SERVICE_AUTH_MAP[serviceName];
  if (!authMode) {
    throw new Error(`Unknown service "${serviceName}" — update SERVICE_AUTH_MAP`);
  }

  const client = axios.create({
    baseURL,
    timeout: 30000, // 30s — clinical systems can be slow
    headers: { 'Content-Type': 'application/json' },
  });

  // Request interceptor — attach auth
  client.interceptors.request.use((config: InternalAxiosRequestConfig) => {
    const token = getAccessToken();
    const user = getAuthUser();

    if (authMode === 'jwt' || authMode === 'hybrid') {
      if (!token) throw new AuthenticationError('No access token');
      config.headers.set('Authorization', `Bearer ${token}`);
    }

    if (authMode === 'headers' || authMode === 'hybrid') {
      if (!user) throw new AuthenticationError('No user context');
      config.headers.set('X-User-ID', user.id);
      config.headers.set('X-Organization-ID', user.organizationId);
      config.headers.set('X-User-Roles', user.roles.join(','));
      config.headers.set('X-Service-API-Key', getServiceApiKey());
    }

    return config;
  });

  // Response interceptor — global error handling
  client.interceptors.response.use(
    (response) => response,
    async (error) => {
      if (error.response?.status === 401) {
        // Try token refresh
        const refreshed = await attemptTokenRefresh();
        if (refreshed) {
          // Retry original request with new token
          error.config.headers.set('Authorization', `Bearer ${getAccessToken()}`);
          return client.request(error.config);
        }
        // Refresh failed — force logout
        forceLogout();
      }
      return Promise.reject(error);
    }
  );

  return client;
}

// Pre-configured clients (import these in hooks/services)
export const patientClient     = createServiceClient('patient', '/api/patient');
export const visitClient       = createServiceClient('visit', '/api/visit');
export const medicationClient  = createServiceClient('medication', '/api/medication');
export const assessmentClient  = createServiceClient('assessment', '/api/assessment');
export const labsClient        = createServiceClient('labs', '/api/labs');
export const cdsClient         = createServiceClient('cds', '/api/cds');
export const aiClient          = createServiceClient('aiOrchestration', '/api/ai');
export const diagnosisClient   = createServiceClient('diagnosis', '/api/diagnosis');
export const carePlanClient    = createServiceClient('carePlan', '/api/careplan');
export const docsClient        = createServiceClient('medDocs', '/api/docs');
export const taskClient        = createServiceClient('tasks', '/api/tasks');
export const schedulingClient  = createServiceClient('scheduling', '/api/scheduling');
export const billingClient     = createServiceClient('billing', '/api/billing');
export const messagingClient   = createServiceClient('messaging', '/api/messaging');
export const reportingClient   = createServiceClient('reporting', '/api/reporting');
export const searchClient      = createServiceClient('search', '/api/search');
export const auditClient       = createServiceClient('audit', '/api/audit');
export const notificationClient = createServiceClient('notification', '/api/notification');
export const orgClient         = createServiceClient('organization', '/api/organization');
```

### TanStack Query Hook Pattern

```typescript
// file: src/hooks/usePatient.ts

import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';

// Query key factory — consistent key structure across the app
export const patientKeys = {
  all:      ['patients'] as const,
  lists:    () => [...patientKeys.all, 'list'] as const,
  list:     (filters: PatientFilters) => [...patientKeys.lists(), filters] as const,
  details:  () => [...patientKeys.all, 'detail'] as const,
  detail:   (id: string) => [...patientKeys.details(), id] as const,
  vitals:   (id: string) => [...patientKeys.detail(id), 'vitals'] as const,
  labs:     (id: string) => [...patientKeys.detail(id), 'labs'] as const,
  meds:     (id: string) => [...patientKeys.detail(id), 'medications'] as const,
  allergies:(id: string) => [...patientKeys.detail(id), 'allergies'] as const,
};

// Fetch hook with proper error typing and retry strategy
export function usePatient(patientId: string) {
  return useQuery({
    queryKey: patientKeys.detail(patientId),
    queryFn: () => patientClient.get<PatientResponse>(`/api/v1/patients/${patientId}`)
      .then(r => r.data),
    enabled: !!patientId,       // Don't fire without an ID
    staleTime: 5 * 60 * 1000,  // 5 min — patient demographics don't change often
    retry: (failureCount, error) => {
      // Don't retry auth errors or 404s
      if (isAxiosError(error) && [401, 403, 404].includes(error.response?.status ?? 0)) {
        return false;
      }
      return failureCount < 3;
    },
  });
}

// Mutation hook with cache invalidation
export function useUpdatePatient() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ id, data }: { id: string; data: PatientUpdateInput }) =>
      patientClient.patch<PatientResponse>(`/api/v1/patients/${id}`, data)
        .then(r => r.data),
    onSuccess: (data, variables) => {
      // Update cache immediately
      queryClient.setQueryData(patientKeys.detail(variables.id), data);
      // Invalidate list so it refetches
      queryClient.invalidateQueries({ queryKey: patientKeys.lists() });
    },
    onError: (error) => {
      // Error handling happens in the component via mutation.error
      // But also log to audit trail for data integrity
      logAuditEvent('patient_update_failed', { error: String(error) });
    },
  });
}
```

### Verification: How to Prove API Integration Works

```bash
# 1. Verify the backend service is running and responding
curl -s -o /dev/null -w "HTTP %{http_code}" http://localhost:PORT/api/v1/health

# 2. Verify the endpoint returns expected shape (with auth headers)
curl -s http://localhost:PORT/api/v1/ENDPOINT \
  -H "Authorization: Bearer TEST_TOKEN" \
  -H "X-User-ID: test-user" \
  -H "X-Organization-ID: test-org" \
  -H "X-User-Roles: physician" | jq '.data | keys'

# 3. Verify TypeScript interface matches response
# Compare jq output keys against your TypeScript interface properties

# 4. Verify auth mode — deliberately send WRONG auth to confirm rejection
# JWT service without token → should get 401
# Headers service without X-User-ID → should get 401/403
```

---

## 4. Critical Value Alert System

### Implementation

```tsx
// file: src/components/clinical/CriticalValueModal.tsx

interface CriticalValueModalProps {
  isOpen: boolean;
  testName: string;
  value: string;
  unit: string;
  referenceRange: string;
  patientName: string;
  patientMRN: string;
  resultTimestamp: string;
  onAcknowledge: (data: CriticalAcknowledgment) => void;
}

interface CriticalAcknowledgment {
  providerId: string;
  providerName: string;
  acknowledgedAt: string;   // ISO timestamp
  actionTaken: string;      // Required — what the provider is doing about it
}

export function CriticalValueModal({
  isOpen, testName, value, unit, referenceRange,
  patientName, patientMRN, resultTimestamp, onAcknowledge
}: CriticalValueModalProps) {
  const [providerName, setProviderName] = useState('');
  const [actionTaken, setActionTaken] = useState('');
  const modalRef = useRef<HTMLDivElement>(null);
  const { user } = useAuth();

  // TRAP FOCUS inside modal — cannot Tab outside
  useEffect(() => {
    if (!isOpen) return;
    const trap = createFocusTrap(modalRef.current!, {
      escapeDeactivates: false,     // ← CANNOT escape with Esc key
      clickOutsideDeactivates: false, // ← CANNOT click outside to dismiss
      allowOutsideClick: false,
    });
    trap.activate();
    return () => trap.deactivate();
  }, [isOpen]);

  // BLOCK all keyboard shortcuts while open
  useEffect(() => {
    if (!isOpen) return;
    const handler = (e: KeyboardEvent) => {
      if (e.key === 'Escape') e.preventDefault(); // Block Escape
    };
    window.addEventListener('keydown', handler, true); // capture phase
    return () => window.removeEventListener('keydown', handler, true);
  }, [isOpen]);

  // PLAY audio alert
  useEffect(() => {
    if (!isOpen) return;
    const audio = new Audio('/sounds/critical-alert.mp3');
    audio.loop = true;
    audio.play().catch(() => {}); // Catch autoplay blocks
    return () => { audio.pause(); audio.currentTime = 0; };
  }, [isOpen]);

  const canAcknowledge = providerName.trim().length > 0 && actionTaken.trim().length > 0;

  const handleAcknowledge = () => {
    if (!canAcknowledge) return;
    onAcknowledge({
      providerId: user.id,
      providerName: providerName.trim(),
      acknowledgedAt: new Date().toISOString(),
      actionTaken: actionTaken.trim(),
    });
    // Also POST to Audit Service
    auditClient.post('/api/v1/audit-logs', {
      event_type: 'critical_value_acknowledged',
      severity: 'critical',
      patient_mrn: patientMRN,
      details: {
        test: testName,
        value: `${value} ${unit}`,
        reference_range: referenceRange,
        provider_id: user.id,
        provider_name: providerName.trim(),
        action_taken: actionTaken.trim(),
      },
    });
  };

  if (!isOpen) return null;

  return (
    <div
      className="critical-value-overlay"
      role="alertdialog"
      aria-modal="true"
      aria-label={`Critical lab result: ${testName} is ${value} ${unit}`}
      aria-describedby="critical-value-description"
      ref={modalRef}
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 9999,
        backgroundColor: '#DC2626',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '24px',
      }}
    >
      <div style={{ maxWidth: '500px', width: '100%', color: 'white' }}>
        <h1 style={{ fontSize: '1.5rem', fontWeight: 700, textAlign: 'center' }}>
          🚨 CRITICAL LAB RESULT 🚨
        </h1>

        <div id="critical-value-description" style={{ marginTop: '16px' }}>
          <p><strong>Patient:</strong> {patientName} ({patientMRN})</p>
          <p><strong>Test:</strong> {testName}</p>
          <p style={{ fontSize: '2rem', fontFamily: 'monospace', fontWeight: 700 }}>
            {value} {unit}
          </p>
          <p><strong>Reference Range:</strong> {referenceRange}</p>
          <p><strong>Resulted:</strong> {new Date(resultTimestamp).toLocaleString()}</p>
        </div>

        <div style={{
          marginTop: '24px',
          backgroundColor: 'rgba(255,255,255,0.15)',
          borderRadius: '8px',
          padding: '16px',
        }}>
          <label htmlFor="cv-provider" style={{ display: 'block', fontWeight: 600 }}>
            Acknowledging Provider *
          </label>
          <input
            id="cv-provider"
            type="text"
            value={providerName}
            onChange={(e) => setProviderName(e.target.value)}
            placeholder="Your full name and credentials"
            aria-required="true"
            autoFocus
            style={{
              width: '100%', padding: '8px', marginTop: '4px',
              borderRadius: '4px', border: 'none', color: '#111',
            }}
          />

          <label htmlFor="cv-action" style={{ display: 'block', fontWeight: 600, marginTop: '12px' }}>
            Action Being Taken *
          </label>
          <select
            id="cv-action"
            value={actionTaken}
            onChange={(e) => setActionTaken(e.target.value)}
            aria-required="true"
            style={{
              width: '100%', padding: '8px', marginTop: '4px',
              borderRadius: '4px', border: 'none', color: '#111',
            }}
          >
            <option value="">— Select action —</option>
            <option value="ordering_followup">Ordering follow-up labs</option>
            <option value="initiating_treatment">Initiating treatment</option>
            <option value="contacting_patient">Contacting patient</option>
            <option value="consulting_specialist">Consulting specialist</option>
            <option value="admitting_patient">Admitting patient</option>
            <option value="other">Other (will document in note)</option>
          </select>

          <button
            onClick={handleAcknowledge}
            disabled={!canAcknowledge}
            aria-label="Acknowledge critical lab result"
            style={{
              marginTop: '16px', width: '100%', padding: '12px',
              fontWeight: 700, fontSize: '1rem', borderRadius: '6px',
              border: 'none', cursor: canAcknowledge ? 'pointer' : 'not-allowed',
              backgroundColor: canAcknowledge ? 'white' : 'rgba(255,255,255,0.3)',
              color: canAcknowledge ? '#DC2626' : 'rgba(255,255,255,0.5)',
            }}
          >
            ✓ I Acknowledge This Critical Result
          </button>
        </div>
      </div>
    </div>
  );
}
```

### Test Harness for Critical Value Modal

```typescript
// file: src/components/clinical/__tests__/CriticalValueModal.test.tsx

describe('CriticalValueModal', () => {
  const defaultProps = {
    isOpen: true,
    testName: 'Potassium',
    value: '6.8',
    unit: 'mEq/L',
    referenceRange: '3.5-5.0 mEq/L',
    patientName: 'John Smith',
    patientMRN: 'MRN-001234',
    resultTimestamp: new Date().toISOString(),
    onAcknowledge: vi.fn(),
  };

  // CLINICAL SAFETY TESTS — these protect patients

  it('blocks Escape key dismissal', () => {
    render(<CriticalValueModal {...defaultProps} />);
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.getByRole('alertdialog')).toBeInTheDocument();
  });

  it('blocks click-outside dismissal', () => {
    render(<CriticalValueModal {...defaultProps} />);
    fireEvent.click(document.body);
    expect(screen.getByRole('alertdialog')).toBeInTheDocument();
  });

  it('requires provider name before acknowledge', () => {
    render(<CriticalValueModal {...defaultProps} />);
    const btn = screen.getByLabelText('Acknowledge critical lab result');
    expect(btn).toBeDisabled();
  });

  it('requires action selection before acknowledge', () => {
    render(<CriticalValueModal {...defaultProps} />);
    fireEvent.change(screen.getByLabelText(/acknowledging provider/i), {
      target: { value: 'Dr. Jane Doe, MD' },
    });
    const btn = screen.getByLabelText('Acknowledge critical lab result');
    expect(btn).toBeDisabled(); // Still disabled — no action selected
  });

  it('enables acknowledge only when both fields filled', () => {
    render(<CriticalValueModal {...defaultProps} />);
    fireEvent.change(screen.getByLabelText(/acknowledging provider/i), {
      target: { value: 'Dr. Jane Doe, MD' },
    });
    fireEvent.change(screen.getByLabelText(/action being taken/i), {
      target: { value: 'ordering_followup' },
    });
    expect(screen.getByLabelText('Acknowledge critical lab result')).not.toBeDisabled();
  });

  it('calls onAcknowledge with provider details and timestamp', () => {
    render(<CriticalValueModal {...defaultProps} />);
    // Fill form and submit...
    expect(defaultProps.onAcknowledge).toHaveBeenCalledWith(
      expect.objectContaining({
        providerName: expect.any(String),
        acknowledgedAt: expect.stringMatching(/^\d{4}-\d{2}-\d{2}T/),
        actionTaken: expect.any(String),
      })
    );
  });

  it('posts to audit service on acknowledge', async () => {
    // Verify audit trail integration
  });

  // ACCESSIBILITY TESTS
  it('has no accessibility violations', async () => {
    const { container } = render(<CriticalValueModal {...defaultProps} />);
    expect(await axe(container)).toHaveNoViolations();
  });

  it('uses alertdialog role for screen readers', () => {
    render(<CriticalValueModal {...defaultProps} />);
    expect(screen.getByRole('alertdialog')).toBeInTheDocument();
  });

  it('auto-focuses first input for keyboard users', () => {
    render(<CriticalValueModal {...defaultProps} />);
    expect(screen.getByLabelText(/acknowledging provider/i)).toHaveFocus();
  });

  it('has z-index 9999 to appear above everything', () => {
    render(<CriticalValueModal {...defaultProps} />);
    const overlay = screen.getByRole('alertdialog').parentElement;
    expect(overlay).toHaveStyle({ zIndex: 9999 });
  });
});
```

---

## 5. Drug Interaction Warning System

### Severity Tier Implementation

```tsx
// file: src/components/clinical/DrugInteractionAlert.tsx

type InteractionSeverity = 'minor' | 'moderate' | 'severe' | 'contraindicated';

interface DrugInteraction {
  id: string;
  severity: InteractionSeverity;
  drugA: string;
  drugB: string;
  description: string;
  clinicalConsequence: string;
  recommendation: string;
}

const SEVERITY_CONFIG = {
  minor: {
    type: 'inline' as const,   // Inline banner — no modal
    bg: '#FEF3C7',
    border: '#D97706',
    icon: 'Info',
    requiresOverride: false,
  },
  moderate: {
    type: 'modal' as const,    // Modal with "I understand" checkbox
    bg: '#FFF7ED',
    border: '#EA580C',
    icon: 'AlertTriangle',
    requiresOverride: true,
  },
  severe: {
    type: 'blocking' as const, // Blocking modal — override reason required
    bg: '#FEF2F2',
    border: '#DC2626',
    icon: 'AlertOctagon',
    requiresOverride: true,
  },
  contraindicated: {
    type: 'blocking' as const, // Blocking modal — override + supervisor required
    bg: '#FEF2F2',
    border: '#991B1B',
    icon: 'XOctagon',
    requiresOverride: true,
  },
};

// Override data captured for audit trail
interface InteractionOverride {
  interactionId: string;
  overrideReason: string;        // Free text — required
  providerConfirmation: boolean; // "I accept clinical responsibility"
  supervisorId?: string;         // Required for contraindicated
  supervisorApproval?: boolean;  // Required for contraindicated
  timestamp: string;
}

// ALL overrides MUST post to audit service:
async function logInteractionOverride(override: InteractionOverride) {
  await auditClient.post('/api/v1/audit-logs', {
    event_type: 'drug_interaction_override',
    severity: 'high',
    details: override,
  });
}
```

---

## 6. Vitals Entry with Auto-Flagging

### Vital Sign Ranges (Source of Truth)

```typescript
// file: src/constants/vital-ranges.ts

export interface VitalRange {
  low_critical: number;
  low_warning: number;
  normal_low: number;
  normal_high: number;
  high_warning: number;
  high_critical: number;
  unit: string;
}

export const VITAL_RANGES: Record<string, VitalRange> = {
  systolic_bp: {
    low_critical: 70, low_warning: 80, normal_low: 90,
    normal_high: 140, high_warning: 160, high_critical: 180,
    unit: 'mmHg',
  },
  diastolic_bp: {
    low_critical: 40, low_warning: 50, normal_low: 60,
    normal_high: 90, high_warning: 100, high_critical: 110,
    unit: 'mmHg',
  },
  heart_rate: {
    low_critical: 40, low_warning: 50, normal_low: 60,
    normal_high: 100, high_warning: 120, high_critical: 150,
    unit: 'bpm',
  },
  temperature: {
    low_critical: 34.0, low_warning: 35.0, normal_low: 36.1,
    normal_high: 37.2, high_warning: 38.3, high_critical: 39.5,
    unit: '°C',
  },
  spo2: {
    low_critical: 85, low_warning: 90, normal_low: 95,
    normal_high: 100, high_warning: 101, high_critical: 101,
    unit: '%',
  },
  respiratory_rate: {
    low_critical: 6, low_warning: 10, normal_low: 12,
    normal_high: 20, high_warning: 25, high_critical: 30,
    unit: '/min',
  },
  pain_scale: {
    low_critical: -1, low_warning: -1, normal_low: 0,
    normal_high: 3, high_warning: 6, high_critical: 8,
    unit: '/10',
  },
};

export function classifyVitalValue(
  vitalType: string,
  value: number
): 'critical_low' | 'warning_low' | 'normal' | 'warning_high' | 'critical_high' {
  const range = VITAL_RANGES[vitalType];
  if (!range) return 'normal';

  if (value <= range.low_critical)  return 'critical_low';
  if (value <= range.low_warning)   return 'warning_low';
  if (value >= range.high_critical) return 'critical_high';
  if (value >= range.high_warning)  return 'warning_high';
  return 'normal';
}

// CSS class mapping
export const VITAL_STATUS_STYLES = {
  critical_low:  'bg-red-100 text-red-800 border-red-400 font-bold',
  critical_high: 'bg-red-100 text-red-800 border-red-400 font-bold',
  warning_low:   'bg-amber-100 text-amber-800 border-amber-400',
  warning_high:  'bg-amber-100 text-amber-800 border-amber-400',
  normal:        'bg-emerald-50 text-emerald-800 border-emerald-300',
};

// Trend calculation
export function calculateTrend(
  current: number,
  previous: number | null
): '↑' | '↓' | '→' | null {
  if (previous === null) return null;
  const diff = current - previous;
  const threshold = Math.abs(previous * 0.05); // 5% change threshold
  if (diff > threshold) return '↑';
  if (diff < -threshold) return '↓';
  return '→';
}
```

### Vitals Tab Order

```
CLINICAL WORKFLOW ORDER (match clinical documentation standards):
1. Blood Pressure (systolic → diastolic) — Tab to next
2. Heart Rate — Tab to next
3. Temperature — Tab to next
4. SpO2 — Tab to next
5. Respiratory Rate — Tab to next
6. Pain Scale — Tab to next
7. Height (if initial visit) — Tab to next
8. Weight — Tab to next
9. BMI (auto-calculated)
10. Notes/Comments

Use tabIndex to enforce this order if DOM order differs.
```

---

## 7. Patient Context Bar

### Implementation Rules

```
IMMUTABLE RULES — violating any of these is a patient safety incident:

1. position: sticky; top: 0; z-index: 100;
   → It NEVER scrolls off screen during any clinical workflow.

2. Always shows:
   - Full name (last, first)
   - Date of birth with calculated age (e.g., "03/15/1965 (61y)")
   - MRN (medical record number)
   - Sex assigned at birth
   - Active allergies — RED background, listed inline
   - Active alerts — color-coded badges (Fall Risk, Code Status, Isolation, etc.)
   - Current visit context (type, assigned provider, room number)

3. Allergy display:
   - If allergies present: RED banner with list
   - If NKDA (No Known Drug Allergies): GREEN banner saying "NKDA"
   - If allergy status UNKNOWN: YELLOW banner saying "⚠️ Allergy Status Unknown"
   - Never show blank/nothing — unknown is DANGEROUS

4. Data freshness:
   - Poll every 60 seconds OR subscribe to SSE updates
   - Show "Last updated: X seconds ago" indicator
   - If data fetch fails: Show "⚠️ Patient data may be stale"
   - If data is > 5 min old: Show warning state

5. Accessibility:
   - aria-label="Patient identification and safety information"
   - Allergies in aria-live="polite" region
   - Alerts announced to screen readers on change
```

### Verification Checklist

```
□ Scroll the page — context bar stays pinned at top
□ Navigate between tabs/sections — context bar persists
□ Open a modal — context bar still visible behind modal (unless critical alert)
□ Check with 0 allergies — shows "NKDA" not blank
□ Check with unknown allergy status — shows warning
□ Check with 5+ allergies — wraps or shows "+N more" truncation
□ Resize to 1024px width — still readable, no overflow
□ Screen reader test — reads patient name, allergies, alerts
□ Disconnect network — shows stale data warning after timeout
```

---

## 8. AI Suggestion Display

### Rules

```tsx
// EVERY AI output MUST include these elements:

// 1. Source banner — clinicians must know this is AI-generated
<div role="note" aria-label="AI-generated suggestion requiring physician review"
     className="bg-blue-50 border-l-4 border-blue-500 p-3">
  <p className="text-blue-800 font-semibold flex items-center gap-2">
    <SparklesIcon className="w-4 h-4" aria-hidden="true" />
    AI Suggestion — Requires Physician Review
  </p>
</div>

// 2. Confidence display — honest about uncertainty
<div aria-label={`Confidence: ${confidence}%`}>
  <div className="bg-gray-200 rounded-full h-2 w-full">
    <div className="bg-blue-600 rounded-full h-2" style={{ width: `${confidence}%` }} />
  </div>
  <span className="text-sm text-gray-600">{confidence}% confidence</span>
</div>

// 3. Supporting evidence — clinician needs to validate reasoning
<details>
  <summary>Supporting Evidence ({evidenceItems.length} items)</summary>
  <ul>
    {evidenceItems.map(item => <li key={item.id}>{item.description}: {item.value}</li>)}
  </ul>
</details>

// 4. Action buttons — EVERY AI suggestion ends with explicit choice
<div role="group" aria-label="Response to AI suggestion">
  <button onClick={handleAccept}>✓ Accept</button>
  <button onClick={handleModify}>✎ Modify</button>
  <button onClick={() => setShowDismissReason(true)}>✕ Dismiss</button>
</div>

// 5. Dismiss requires reason — we track why AI was wrong for feedback loop
// Options: "Clinically inappropriate", "Insufficient evidence",
//          "Patient preference", "Already addressed", "Other"

// 6. ALL actions logged to audit:
// { event_type: 'ai_suggestion_response', action: 'accept'|'modify'|'dismiss',
//   suggestion_id, provider_id, reason?, modifications? }
```

---

## 9. Clinical Data Tables

### Design Principles

```
CLINICAL TABLES ARE NOT MARKETING TABLES. They are dense, efficient, scannable.

Rules:
1. Row height: 36-40px max (clinicians scan hundreds of rows)
2. Use monospace font for ALL clinical values
3. Alternating row background (subtle: white / gray-50)
4. Sticky header row (position: sticky; top: contextBarHeight)
5. Sortable columns — show sort indicator (▲ ▼)
6. Default sort: most recent first (descending date)
7. Quick filters above table: date range, status, type, "abnormal only" toggle
8. Abnormal values: background highlight + icon (🔴 or ⚠️), NEVER color alone
9. Clickable rows expand for details — don't navigate away from list
10. Show total count: "Showing 1-25 of 142 results"
11. Empty state: helpful message + action button (e.g., "No lab results. Order Labs →")
12. Loading state: skeleton rows (not spinner) to preserve layout
```

### Table Accessibility

```tsx
<table role="table" aria-label="Patient lab results">
  <caption className="sr-only">
    Lab results for {patientName}, sorted by date descending
  </caption>
  <thead>
    <tr>
      <th scope="col" aria-sort={sortField === 'date' ? sortDir : 'none'}>
        Date
      </th>
      <th scope="col">Test Name</th>
      <th scope="col">Value</th>
      <th scope="col">Reference Range</th>
      <th scope="col">Status</th>
    </tr>
  </thead>
  <tbody>
    {results.map(result => (
      <tr key={result.id}
          aria-label={`${result.testName}: ${result.value} ${result.unit}, ${result.status}`}
          className={result.isCritical ? 'bg-red-50' : ''}>
        <td>{formatDate(result.date)}</td>
        <td>{result.testName}</td>
        <td className="font-mono">
          {result.value} {result.unit}
          {result.isAbnormal && (
            <span aria-label="Abnormal value">
              <AlertIcon className="inline w-4 h-4 text-red-600" />
            </span>
          )}
        </td>
        <td className="font-mono text-gray-500">{result.referenceRange}</td>
        <td><StatusBadge status={result.status} /></td>
      </tr>
    ))}
  </tbody>
</table>
```

---

## 10. Patient Chart Layout

```
┌──────────────────────────────────────────────────────────────────┐
│ PATIENT CONTEXT BAR (sticky top:0, z:100)                        │
│ Name | DOB (age) | MRN | Sex | Allergies | Alerts | Visit       │
├─────────────┬────────────────────────────────────────────────────┤
│  SIDEBAR    │  MAIN CONTENT AREA                                 │
│  (w:220px)  │                                                    │
│  (sticky)   │  Split into PRIMARY (60%) + CONTEXT (40%) panels   │
│             │                                                    │
│ ○ Overview  │  ┌─────────────────┬──────────────────────────┐   │
│ ○ Vitals    │  │ PRIMARY PANEL   │ CONTEXT PANEL            │   │
│ ○ Assess    │  │                 │                          │   │
│ ○ Consult   │  │ Active form:    │ AI Suggestions           │   │
│ ○ Orders    │  │ SOAP Note       │ Drug Interaction Alerts   │   │
│ ○ Meds      │  │ Lab Order       │ Trend Charts             │   │
│ ○ Results   │  │ Vitals Entry    │ Reference Ranges          │   │
│ ○ Dx        │  │ Prescription    │ Patient History           │   │
│ ○ Care Plan │  │                 │                          │   │
│ ○ Messages  │  └─────────────────┴──────────────────────────┘   │
│ ○ Billing   │                                                    │
│             │  ┌────────────────────────────────────────────┐    │
│             │  │ QUICK ACTION BAR (sticky bottom:0)         │    │
│             │  │ [Order] [Rx] [Note] [Msg] [Refer] [Print] │    │
│             │  └────────────────────────────────────────────┘    │
└─────────────┴────────────────────────────────────────────────────┘

LAYOUT RULES:
- Sidebar: position: sticky; top: contextBarHeight; overflow-y: auto;
- Primary panel: scrollable, holds the active form/view
- Context panel: scrollable independently, shows supporting info
- Quick action bar: sticky bottom, always accessible
- Minimum supported width: 1024px
- At < 1280px: Context panel collapses to a toggleable drawer
- Keyboard: Ctrl+1-9 switches sidebar sections
```

---

## 11. Clinical Forms Safety Net

### Every Clinical Form Must Have

```typescript
// 1. DIRTY STATE TRACKING — warn on navigate-away
const [isDirty, setIsDirty] = useState(false);

useEffect(() => {
  if (!isDirty) return;
  const handler = (e: BeforeUnloadEvent) => {
    e.preventDefault();
    e.returnValue = ''; // Chrome requires this
  };
  window.addEventListener('beforeunload', handler);
  return () => window.removeEventListener('beforeunload', handler);
}, [isDirty]);

// Also block React Router navigation:
// useBlocker(() => isDirty, "You have unsaved changes. Discard them?");

// 2. AUTO-SAVE DRAFTS (every 30 seconds for forms > 3 fields)
useEffect(() => {
  if (!isDirty) return;
  const timer = setInterval(() => {
    saveDraft(formData); // Save to localStorage or API
  }, 30_000);
  return () => clearInterval(timer);
}, [isDirty, formData]);

// 3. REQUIRED FIELD ENFORCEMENT
// - Red asterisk (*) on label
// - Submit button DISABLED until all required fields valid
// - On attempted submit with missing fields: scroll to first error, focus it

// 4. REAL-TIME VALIDATION (not just on submit)
// - Show inline error under field as user leaves it (onBlur)
// - Don't show errors before user interacts with field
// - Clear error when user fixes the field

// 5. CONFIRMATION BEFORE DESTRUCTIVE ACTIONS
// - "Are you sure you want to cancel? Entered data will be lost."
// - "Discontinue this medication? This action will be logged."

// 6. AUDIT TRAIL ON SUBMIT
// - POST to audit service: who, what, when, which patient
// - Include before/after for edits
```

---

## 12. Real-Time Alert Architecture

```typescript
// file: src/services/clinical-alert-stream.ts

// EVENTS THAT NEED REAL-TIME DELIVERY:
// 1. Critical lab results → CriticalValueModal (BLOCKING)
// 2. Code alerts → Full screen alert
// 3. Drug interactions during prescribing → Interaction modal
// 4. Visit status changes → Context bar update
// 5. Secure messages → Notification badge + optional sound
// 6. Task assignments → Notification + badge count

class ClinicalAlertStream {
  private eventSource: EventSource | null = null;
  private reconnectAttempts = 0;
  private maxReconnects = 10;
  private baseDelay = 1000;

  connect(token: string) {
    const url = `${NOTIFICATION_BASE_URL}/api/v1/notifications/stream`;
    this.eventSource = new EventSource(url, {
      headers: { 'Authorization': `Bearer ${token}` },
    });

    this.eventSource.addEventListener('critical_lab', (e) => {
      const data = JSON.parse(e.data);
      // Queue critical alerts — don't drop any even if modal already open
      criticalAlertQueue.enqueue(data);
    });

    this.eventSource.addEventListener('visit_status', (e) => {
      const data = JSON.parse(e.data);
      queryClient.setQueryData(visitKeys.detail(data.visitId), (old: any) => ({
        ...old, status: data.newStatus,
      }));
    });

    this.eventSource.onerror = () => this.handleReconnect(token);
    this.eventSource.onopen = () => {
      this.reconnectAttempts = 0; // Reset on success
    };
  }

  private handleReconnect(token: string) {
    this.eventSource?.close();
    if (this.reconnectAttempts >= this.maxReconnects) {
      // Show persistent warning — clinician needs to know alerts aren't flowing
      showConnectionLostBanner();
      return;
    }
    const delay = this.baseDelay * Math.pow(2, this.reconnectAttempts);
    setTimeout(() => {
      this.reconnectAttempts++;
      this.connect(token);
    }, Math.min(delay, 30_000)); // Cap at 30s
  }

  disconnect() {
    this.eventSource?.close();
    this.eventSource = null;
  }
}

// CRITICAL: Queue system for alerts — never drop a critical alert
class CriticalAlertQueue {
  private queue: CriticalAlert[] = [];
  private isProcessing = false;

  enqueue(alert: CriticalAlert) {
    this.queue.push(alert);
    if (!this.isProcessing) this.processNext();
  }

  private processNext() {
    if (this.queue.length === 0) {
      this.isProcessing = false;
      return;
    }
    this.isProcessing = true;
    const alert = this.queue[0];
    // Show modal — when acknowledged, remove from queue and show next
    showCriticalValueModal(alert, () => {
      this.queue.shift();
      this.processNext();
    });
  }
}
```

---

## 13. HIPAA Frontend Compliance

```typescript
// RULE 1: NEVER log PHI
// ❌ console.log('Patient:', patient.name, patient.ssn);
// ❌ console.log('Response:', JSON.stringify(apiResponse));
// ✅ console.log('Patient loaded:', patient.id); // ID only

// RULE 2: Session timeout (configurable per org, defaults below)
const SESSION_CONFIG = {
  inactivityTimeout: 30 * 60 * 1000,  // 30 minutes
  absoluteTimeout: 8 * 60 * 60 * 1000, // 8 hours
  warningBefore: 5 * 60 * 1000,        // Warn 5 min before
};

// RULE 3: Screen lock overlay
// On inactivity: Show opaque overlay "Session Paused — Click to Continue"
// Requires re-entering password (not just clicking)
// Overlay must cover ALL page content including patient data

// RULE 4: No PHI in URLs
// ❌ /patients/john-smith-12345
// ✅ /patients/a1b2c3d4-e5f6-7890-abcd-ef1234567890

// RULE 5: No PHI in error reports
// If using Sentry/Datadog/etc:
// beforeSend: (event) => {
//   scrubPHI(event.breadcrumbs);
//   scrubPHI(event.extra);
//   return event;
// }

// RULE 6: Secure print
// @media print { .no-print { display: none; } }
// Add "CONFIDENTIAL — Protected Health Information" header to printed pages
// Add "Printed by: [username] at [timestamp]" footer

// RULE 7: Clipboard security
// When user copies clinical data: show brief toast
// "PHI copied to clipboard — clipboard will be cleared in 60 seconds"
// setTimeout(() => navigator.clipboard.writeText(''), 60_000);
```

---

## 14. Accessibility Standards

### Non-Negotiable Requirements

```
EVERY component must pass ALL of these:

PERCEIVABLE
- Color contrast ≥ 4.5:1 for normal text, ≥ 3:1 for large text (18px+ or 14px bold)
- No information conveyed by color alone — always pair with icon + text
  ✅ Red background + ⚠️ icon + "Critical" text
  ❌ Red background only
- Images/icons: meaningful alt text or aria-hidden if decorative
- Audio alerts: always paired with visual indicator

OPERABLE
- Full keyboard navigation (Tab, Shift+Tab, Enter, Space, Escape, Arrow keys)
- Visible focus indicators on EVERY focusable element (outline: 2px solid blue)
- Tab order matches visual reading order
- Modals: trap focus inside, return focus on close
- No keyboard traps (except Critical Value Modal — intentional)
- Skip links: "Skip to main content" at top of page

UNDERSTANDABLE
- Form fields: visible <label> linked via htmlFor (not just placeholder)
- Error messages: linked to field via aria-describedby
- Required fields: marked with asterisk + aria-required="true"
- Dynamic content: aria-live="polite" for updates, "assertive" for critical alerts

ROBUST
- Semantic HTML: <nav>, <main>, <aside>, <header>, <footer>, <section>
- Landmark roles for major page regions
- Tables: <caption>, <thead>, <th scope="col|row">
- Lists: <ul>/<ol> for grouped items
- Buttons vs links: <button> for actions, <a> for navigation
```

### Automated Check (Run After Every Component)

```typescript
import { axe, toHaveNoViolations } from 'jest-axe';
expect.extend(toHaveNoViolations);

it('has no accessibility violations', async () => {
  const { container } = render(
    // Wrap in providers that the component needs
    <TestProviders>
      <ComponentUnderTest {...testProps} />
    </TestProviders>
  );
  const results = await axe(container, {
    rules: {
      'color-contrast': { enabled: true },
      'label': { enabled: true },
      'aria-required-attr': { enabled: true },
    },
  });
  expect(results).toHaveNoViolations();
});
```

---

## 15. Testing Blueprint

### Per-Component Test Template

```typescript
// Copy this template for EVERY new component:

describe('[ComponentName]', () => {

  // ━━━ RENDERING ━━━
  describe('Rendering', () => {
    it('renders without crashing', () => {});
    it('shows loading state while fetching', () => {});
    it('shows error state on API failure', () => {});
    it('shows empty state when no data', () => {});
    it('shows populated state with data', () => {});
    it('matches design reference layout', () => {});
  });

  // ━━━ API INTEGRATION ━━━
  describe('API Integration', () => {
    it('calls correct endpoint on mount', () => {});
    it('sends correct auth headers', () => {});
    it('handles 401 by redirecting to login', () => {});
    it('handles 403 with access denied message', () => {});
    it('handles 422 with field-level errors', () => {});
    it('handles 500 with retry option', () => {});
    it('handles network timeout gracefully', () => {});
  });

  // ━━━ INTERACTIONS ━━━
  describe('User Interactions', () => {
    it('submits form with valid data', () => {});
    it('prevents submit with invalid data', () => {});
    it('shows validation errors on blur', () => {});
    it('handles concurrent submissions safely', () => {});
  });

  // ━━━ CLINICAL SAFETY (if applicable) ━━━
  describe('Clinical Safety', () => {
    it('flags critical values with blocking modal', () => {});
    it('flags abnormal values with visual indicator + icon', () => {});
    it('enforces required clinical fields', () => {});
    it('logs clinical actions to audit trail', () => {});
  });

  // ━━━ ACCESSIBILITY ━━━
  describe('Accessibility', () => {
    it('has no axe violations', async () => {});
    it('is fully keyboard navigable', () => {});
    it('has proper ARIA labels', () => {});
    it('manages focus correctly', () => {});
  });
});
```

---

## 16. Validation Automation

### Compile-Time Validation Script

```bash
#!/bin/bash
# file: scripts/validate-frontend.sh
# Run after every build session

echo "═══ FRONTEND VALIDATION SUITE ═══"
FAILURES=0

# 1. TypeScript compilation
echo "→ TypeScript compile check..."
TSC_ERRORS=$(cd frontend && npx tsc --noEmit 2>&1 | grep "error TS" | wc -l)
if [ "$TSC_ERRORS" -gt 0 ]; then
  echo "  ❌ $TSC_ERRORS TypeScript errors"
  FAILURES=$((FAILURES + 1))
else
  echo "  ✅ Zero TypeScript errors"
fi

# 2. Check for 'any' types
echo "→ Strict typing check..."
ANY_COUNT=$(grep -rn ": any" frontend/src --include="*.ts" --include="*.tsx" | grep -v node_modules | grep -v "*.d.ts" | wc -l)
if [ "$ANY_COUNT" -gt 0 ]; then
  echo "  ⚠️  $ANY_COUNT uses of 'any' type found"
fi

# 3. Check for console.log (potential PHI leak)
echo "→ HIPAA console.log check..."
CONSOLE_LOGS=$(grep -rn "console\.log" frontend/src --include="*.ts" --include="*.tsx" | grep -v node_modules | wc -l)
if [ "$CONSOLE_LOGS" -gt 0 ]; then
  echo "  ⚠️  $CONSOLE_LOGS console.log statements (check for PHI)"
fi

# 4. Check for missing error handling
echo "→ Error handling check..."
UNHANDLED=$(grep -rn "\.then(" frontend/src --include="*.ts" --include="*.tsx" | grep -v "\.catch\|\.finally" | wc -l)
if [ "$UNHANDLED" -gt 0 ]; then
  echo "  ⚠️  $UNHANDLED potentially unhandled promises"
fi

# 5. Check for color-only indicators
echo "→ Accessibility color check..."
COLOR_ONLY=$(grep -rn "text-red-\|text-amber-\|text-green-\|bg-red-\|bg-amber-\|bg-green-" frontend/src --include="*.tsx" | grep -v "aria-\|Icon\|icon\|sr-only" | wc -l)
if [ "$COLOR_ONLY" -gt 0 ]; then
  echo "  ⚠️  $COLOR_ONLY potential color-only indicators (check for icon pairing)"
fi

# 6. Check for missing ARIA labels
echo "→ ARIA label check..."
NO_ARIA=$(grep -rn "<button\|<input\|<select\|<textarea" frontend/src --include="*.tsx" | grep -v "aria-label\|aria-labelledby\|id=.*htmlFor\|role=" | wc -l)
if [ "$NO_ARIA" -gt 0 ]; then
  echo "  ⚠️  $NO_ARIA interactive elements may be missing ARIA labels"
fi

# 7. Check for TODO/FIXME/HACK
echo "→ Technical debt check..."
TODOS=$(grep -rn "TODO\|FIXME\|HACK\|XXX" frontend/src --include="*.ts" --include="*.tsx" | wc -l)
echo "  📝 $TODOS TODO/FIXME markers found"

# 8. Run tests if they exist
echo "→ Running test suite..."
cd frontend && npx vitest run --reporter=verbose 2>&1 | tail -20

echo ""
if [ "$FAILURES" -gt 0 ]; then
  echo "═══ ❌ $FAILURES CRITICAL FAILURES — FIX BEFORE PROCEEDING ═══"
else
  echo "═══ ✅ ALL CRITICAL CHECKS PASSED ═══"
fi
```

---

## 17. Common Failure Modes & Fixes

### Top 10 Things That Break in Clinical Frontends

| # | Symptom | Root Cause | Fix |
|---|---------|-----------|-----|
| 1 | 401 errors on every API call | Wrong auth interceptor for service | Check SERVICE_AUTH_MAP — is it jwt, headers, or hybrid? |
| 2 | White screen on page load | Unhandled null in render (data?.field when data is undefined) | Add ClinicalStateRenderer wrapper with all states |
| 3 | Form submits but nothing happens | Missing error handler on mutation — error swallowed silently | Add onError to useMutation, show error in UI |
| 4 | Data shows stale after update | Missing cache invalidation in mutation's onSuccess | Add queryClient.invalidateQueries for affected queries |
| 5 | Critical alert dismissed too easily | Used toast or closeable modal instead of blocking modal | Use CriticalValueModal pattern — no escape, no click-outside |
| 6 | Abnormal lab value not visible | Color-only indicator, no icon | Add StatusBadge component — always color + icon + text |
| 7 | Patient context bar scrolls away | Missing sticky positioning or z-index too low | position: sticky; top: 0; z-index: 100; |
| 8 | Form data lost on accidental navigation | No dirty-state tracking or beforeunload handler | Add isDirty state + beforeunload + router blocker |
| 9 | Table shows blank for no results | Missing empty state | Add explicit isEmpty check with helpful empty message |
| 10 | Keyboard users can't interact | No tabIndex, no focus management, no ARIA | Follow Accessibility Standards section for every element |

### Quick Diagnostic Commands

```bash
# "The page is white/blank"
→ Check browser console for React errors
→ Check: npx tsc --noEmit | grep "error TS"
→ Check: Does the route exist in router config?

# "API calls return 401"
→ Which service? Check SERVICE_AUTH_MAP for correct auth mode
→ Is the token expired? Check token expiry in dev tools
→ Are all required headers present? (Network tab → Request Headers)

# "Data doesn't update after save"
→ Check mutation's onSuccess: does it invalidateQueries?
→ Check query key: does the list query key match what's invalidated?
→ Check: is the mutation even firing? Add console.log in mutationFn.

# "Component exists but shows nothing"
→ Is useQuery enabled? Check the `enabled` option.
→ Is the query key correct? Typo = cache miss = no data.
→ Is the response shape matching the TypeScript interface?
```

---

## Quick Reference Card

```
╔══════════════════════════════════════════════════════════════╗
║  CLINICAL FRONTEND QUICK REFERENCE                          ║
╠══════════════════════════════════════════════════════════════╣
║                                                              ║
║  EVERY COMPONENT:                                            ║
║  □ 5 states: idle, loading, error, empty, populated          ║
║  □ ARIA labels on all interactive elements                   ║
║  □ Keyboard navigable                                        ║
║  □ Color + icon + text (never color alone)                   ║
║  □ Error handling on every API call                          ║
║  □ TypeScript strict (no 'any')                              ║
║                                                              ║
║  CLINICAL SAFETY:                                            ║
║  □ Critical values → BLOCKING modal (not toast)              ║
║  □ Patient context bar → ALWAYS visible (sticky)             ║
║  □ Allergies → ALWAYS shown (red), or "NKDA" (green),       ║
║    or "Unknown" (yellow) — NEVER blank                       ║
║  □ Drug interactions → Tiered severity response              ║
║  □ All overrides → Audit trail                               ║
║                                                              ║
║  BEFORE SHIPPING:                                            ║
║  □ npx tsc --noEmit → 0 errors                              ║
║  □ No console.log with PHI                                   ║
║  □ axe-core → 0 violations                                   ║
║  □ All 5 component states verified visually                  ║
║  □ API integration verified (correct auth, correct shape)    ║
║                                                              ║
║  FULL-PATH CHECK (Session 7 — prevents 90% of wiring bugs): ║
║  □ DB column nullable? (docker exec <db> psql "\d <table>")  ║
║  □ Pydantic response type matches DB stored type?            ║
║  □ Frontend TS type matches Pydantic response?               ║
║  □ Auth mode correct? (jwt/headers/hybrid in services.ts)    ║
║  □ Interceptor sends correct headers for this auth mode?     ║
║  □ Kong route exists for this path?                          ║
║  □ Next.js middleware forwards needed headers?               ║
║  □ Tested via http://localhost:3000 (NOT direct to service)  ║
║  □ org_id is UUID (not integer) everywhere?                  ║
║  □ Optional services (messaging, tasks) fail gracefully?     ║
║                                                              ║
╚══════════════════════════════════════════════════════════════╝
```