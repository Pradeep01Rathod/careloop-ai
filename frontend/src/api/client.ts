import type {
  ActionIntentResponse,
  AppointmentBookRequest,
  AppointmentBookingResponse,
  AppointmentReadResponse,
  AuthMeResponse,
  ConversationMessageRequest,
  ConversationResponse,
  ConversationStartRequest,
  ConversationStatusResponse,
  DemoTokenRequest,
  DemoTokenResponse,
  DepartmentItem,
  DoctorItem,
  HandoffAcknowledgeRequest,
  HandoffAssignRequest,
  HandoffOverdueEscalationResponse,
  HandoffResolveRequest,
  HandoffStaffListResponse,
  HandoffTaskDetail,
  HandoffTaskListResponse,
  HealthResponse,
  HospitalItem,
  KnowledgeDocumentListResponse,
  KnowledgeQueryRequest,
  KnowledgeQueryResponse,
  PatientJourneyResponse,
  ReadinessResponse,
  RecoveryRetryResponse,
  RecoveryTaskListResponse,
  SlotItem,
  VoiceConversationStartRequest,
  VoiceInterruptResponse,
  VoiceLanguage,
  VoiceStatusResponse,
  VoiceTurnResponse,
} from "../types/api";

export class CareLoopApiError extends Error {
  status: number;
  code: string;
  details: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    message: string,
    details: Record<string, unknown> = {}
  ) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export class CareLoopApiClient {
  private baseUrl: string;
  private token: string | null;

  constructor(
    baseUrl: string = import.meta.env.VITE_API_BASE_URL ?? "",
    token: string | null = null
  ) {
    this.baseUrl = baseUrl.replace(/\/$/, "");
    this.token = token;
  }

  setToken(token: string | null): void {
    this.token = token;
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers = new Headers(init.headers ?? {});
    if (this.token) {
      headers.set("Authorization", `Bearer ${this.token}`);
    }
    if (
      init.body &&
      typeof init.body === "string" &&
      !headers.has("Content-Type")
    ) {
      headers.set("Content-Type", "application/json");
    }

    const res = await fetch(`${this.baseUrl}${path}`, {
      ...init,
      headers,
    });

    if (!res.ok) {
      let code = `HTTP_${res.status}`;
      let message = res.statusText;
      let details: Record<string, unknown> = {};
      try {
        const body = await res.json();
        if (body?.error) {
          code = body.error.code ?? code;
          message = body.error.message ?? message;
          details = body.error.details ?? {};
        }
      } catch {
        // Keep HTTP status message
      }
      throw new CareLoopApiError(res.status, code, message, details);
    }
    return (await res.json()) as T;
  }

  // --- Operational Readiness ---
  getHealth(): Promise<HealthResponse> {
    return this.request<HealthResponse>("/health");
  }

  async getReadiness(): Promise<ReadinessResponse> {
    const res = await fetch(`${this.baseUrl}/ready`);
    if (res.status === 200 || res.status === 503) {
      const body = (await res.json()) as ReadinessResponse;
      if (body && typeof body.database_ready === "boolean") {
        return body;
      }
    }
    throw new CareLoopApiError(res.status, `HTTP_${res.status}`, res.statusText);
  }

  // --- Patient Text Conversations ---
  startConversation(
    payload: ConversationStartRequest = {}
  ): Promise<ConversationResponse> {
    return this.request<ConversationResponse>("/api/v1/conversations", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  sendMessage(
    conversationId: string,
    payload: ConversationMessageRequest
  ): Promise<ConversationResponse> {
    return this.request<ConversationResponse>(
      `/api/v1/conversations/${conversationId}/messages`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  }

  getConversationStatus(
    conversationId: string
  ): Promise<ConversationStatusResponse> {
    return this.request<ConversationStatusResponse>(
      `/api/v1/conversations/${conversationId}/status`
    );
  }

  // --- Voice Pipeline & Interruption ---
  startVoiceConversation(
    payload: VoiceConversationStartRequest = {}
  ): Promise<VoiceTurnResponse> {
    return this.request<VoiceTurnResponse>("/api/v1/voice/conversations", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  sendVoiceTurn(
    conversationId: string,
    audioBytes: Blob | ArrayBuffer,
    options: {
      language?: VoiceLanguage;
      messageId?: string;
      streamTts?: boolean;
      contentType?: string;
    } = {}
  ): Promise<VoiceTurnResponse> {
    const params = new URLSearchParams();
    if (options.language) params.set("language", options.language);
    if (options.messageId) params.set("message_id", options.messageId);
    if (options.streamTts) params.set("stream_tts", "true");
    const qs = params.toString() ? `?${params.toString()}` : "";

    return this.request<VoiceTurnResponse>(
      `/api/v1/voice/conversations/${conversationId}/turn${qs}`,
      {
        method: "POST",
        headers: {
          "Content-Type": options.contentType ?? "audio/wav",
        },
        body: audioBytes,
      }
    );
  }

  getVoiceStatus(conversationId: string): Promise<VoiceStatusResponse> {
    return this.request<VoiceStatusResponse>(
      `/api/v1/voice/conversations/${conversationId}/status`
    );
  }

  interruptVoice(
    conversationId: string,
    reason = "patient_barge_in"
  ): Promise<VoiceInterruptResponse> {
    return this.request<VoiceInterruptResponse>(
      `/api/v1/voice/conversations/${conversationId}/interrupt?reason=${encodeURIComponent(reason)}`,
      { method: "POST" }
    );
  }

  buildVoiceStreamWebSocketUrl(conversationId: string): string {
    const wsBase = this.baseUrl
      ? this.baseUrl.replace(/^http/i, "ws")
      : `${window.location.protocol === "https:" ? "wss:" : "ws:"}//${window.location.host}`;
    const tok = this.token ? `?token=${encodeURIComponent(this.token)}` : "";
    return `${wsBase}/api/v1/voice/conversations/${conversationId}/stream${tok}`;
  }

  // --- Synthetic Demo & Verified Auth ---
  getAuthMe(): Promise<AuthMeResponse> {
    return this.request<AuthMeResponse>("/api/v1/auth/me");
  }

  issueDemoToken(
    payload: DemoTokenRequest,
    bootstrapKey: string
  ): Promise<DemoTokenResponse> {
    return this.request<DemoTokenResponse>("/api/v1/auth/demo-token", {
      method: "POST",
      headers: {
        "X-Demo-Bootstrap-Key": bootstrapKey,
      },
      body: JSON.stringify(payload),
    });
  }

  // --- Hospital Catalog Discovery ---
  listHospitals(): Promise<{ items: HospitalItem[] }> {
    return this.request<{ items: HospitalItem[] }>("/api/v1/hospitals");
  }

  listDepartments(hospitalId: string): Promise<{ items: DepartmentItem[] }> {
    return this.request<{ items: DepartmentItem[] }>(
      `/api/v1/departments?hospital_id=${encodeURIComponent(hospitalId)}`
    );
  }

  listDoctors(
    hospitalId: string,
    departmentId?: string
  ): Promise<{ items: DoctorItem[] }> {
    const params = new URLSearchParams({ hospital_id: hospitalId });
    if (departmentId) params.set("department_id", departmentId);
    return this.request<{ items: DoctorItem[] }>(
      `/api/v1/doctors?${params.toString()}`
    );
  }

  listAvailableSlots(
    hospitalId: string,
    doctorId?: string
  ): Promise<{ items: SlotItem[] }> {
    const params = new URLSearchParams({ hospital_id: hospitalId });
    if (doctorId) params.set("doctor_id", doctorId);
    return this.request<{ items: SlotItem[] }>(
      `/api/v1/slots?${params.toString()}`
    );
  }

  // --- Atomic Appointment Booking & Readback ---
  bookAppointment(
    payload: AppointmentBookRequest,
    idempotencyKey: string
  ): Promise<AppointmentBookingResponse> {
    return this.request<AppointmentBookingResponse>("/api/v1/appointments", {
      method: "POST",
      headers: {
        "Idempotency-Key": idempotencyKey,
      },
      body: JSON.stringify(payload),
    });
  }

  getAppointment(appointmentId: string): Promise<AppointmentReadResponse> {
    return this.request<AppointmentReadResponse>(
      `/api/v1/appointments/${appointmentId}`
    );
  }

  // --- Recovery Status ---
  getActionStatus(actionId: string): Promise<ActionIntentResponse> {
    return this.request<ActionIntentResponse>(`/api/v1/actions/${actionId}`);
  }

  getJourneyStatus(journeyId: string): Promise<PatientJourneyResponse> {
    return this.request<PatientJourneyResponse>(
      `/api/v1/journeys/${journeyId}`
    );
  }

  listRecoveryTasks(filters: {
    resolution_status?: string;
    failure_category?: string;
  } = {}): Promise<RecoveryTaskListResponse> {
    const params = new URLSearchParams();
    if (filters.resolution_status) {
      params.set("resolution_status", filters.resolution_status);
    }
    if (filters.failure_category) {
      params.set("failure_category", filters.failure_category);
    }
    const qs = params.toString() ? `?${params.toString()}` : "";
    return this.request<RecoveryTaskListResponse>(
      `/api/v1/recovery/tasks${qs}`
    );
  }

  retryRecoveryTask(taskId: string): Promise<RecoveryRetryResponse> {
    return this.request<RecoveryRetryResponse>(
      `/api/v1/recovery/tasks/${taskId}/retry`,
      { method: "POST" }
    );
  }

  // --- Knowledge & Source References ---
  listKnowledgeDocuments(
    approvedOnly = true
  ): Promise<KnowledgeDocumentListResponse> {
    return this.request<KnowledgeDocumentListResponse>(
      `/api/v1/knowledge/documents?approved_only=${approvedOnly}`
    );
  }

  queryKnowledge(
    payload: KnowledgeQueryRequest
  ): Promise<KnowledgeQueryResponse> {
    return this.request<KnowledgeQueryResponse>("/api/v1/knowledge/query", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  // --- Staff Handoff Queue ---
  listHandoffs(filters: {
    resolution_status?: string;
    priority?: string;
    queue_name?: string;
    overdue_only?: boolean;
  } = {}): Promise<HandoffTaskListResponse> {
    const params = new URLSearchParams();
    if (filters.resolution_status) {
      params.set("resolution_status", filters.resolution_status);
    }
    if (filters.priority) params.set("priority", filters.priority);
    if (filters.queue_name) params.set("queue_name", filters.queue_name);
    if (filters.overdue_only) params.set("overdue_only", "true");
    const qs = params.toString() ? `?${params.toString()}` : "";
    return this.request<HandoffTaskListResponse>(`/api/v1/handoffs${qs}`);
  }

  getHandoff(handoffId: string): Promise<HandoffTaskDetail> {
    return this.request<HandoffTaskDetail>(`/api/v1/handoffs/${handoffId}`);
  }

  assignHandoff(
    handoffId: string,
    payload: HandoffAssignRequest
  ): Promise<HandoffTaskDetail> {
    return this.request<HandoffTaskDetail>(`/api/v1/handoffs/${handoffId}/assign`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  acknowledgeHandoff(
    handoffId: string,
    payload: HandoffAcknowledgeRequest = {}
  ): Promise<HandoffTaskDetail> {
    return this.request<HandoffTaskDetail>(
      `/api/v1/handoffs/${handoffId}/acknowledge`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  }

  resolveHandoff(
    handoffId: string,
    payload: HandoffResolveRequest
  ): Promise<HandoffTaskDetail> {
    return this.request<HandoffTaskDetail>(
      `/api/v1/handoffs/${handoffId}/resolve`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  }

  escalateOverdueHandoffs(): Promise<HandoffOverdueEscalationResponse> {
    return this.request<HandoffOverdueEscalationResponse>(
      "/api/v1/handoffs/escalate-overdue",
      { method: "POST" }
    );
  }

  listStaffOptions(): Promise<HandoffStaffListResponse> {
    return this.request<HandoffStaffListResponse>("/api/v1/handoffs/staff");
  }
}
