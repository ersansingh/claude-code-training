# Lab Report Upload & Review Portal: Specification (Draft v0.1)

**Client:** Mid-size clinic network (name TBC)
**Prepared:** 2026-12-17
**Source:** Client discovery call, 2026-12-17 (brief verbal requirements only)
**Status:** Draft for client validation. Many items are assumptions; see Section 10 (Assumptions) and Section 11 (Open Questions).

---

## 1. Summary

The client wants a patient-facing portal where patients upload lab reports (PDF or image files). Clinic doctors review each upload, add clinical notes, and mark it reviewed. The patient is then notified that the review is complete. The system must integrate with the client's existing Electronic Health Record (EHR) system. The EHR vendor and integration method are not yet known.

## 2. Goals and Non-Goals

### 2.1 Goals
- G1. Give patients a secure, simple way to submit external lab reports to their clinic.
- G2. Give doctors one queue to review uploaded reports and record notes.
- G3. Tell patients automatically when their report has been reviewed.
- G4. Keep uploaded reports and doctor notes in sync with the patient's record in the EHR.
- G5. Meet healthcare privacy and security obligations (HIPAA assumed; see A1).

### 2.2 Non-Goals (proposed for v1)
- Automated interpretation, OCR-based value extraction or AI diagnosis of lab results.
- Ordering labs or direct integration with lab providers (e.g., Quest, LabCorp).
- Appointment booking, billing, messaging/chat between patient and doctor (beyond the review notification).
- Replacing the client's existing patient portal, if one exists (see Q3).
- Native mobile apps (responsive web only in v1).

## 3. Stakeholders and Users

| Role | Description | Primary needs |
|---|---|---|
| Patient | Registered patient of a clinic in the network | Upload reports easily, know when they've been reviewed, read doctor's notes (if shared) |
| Doctor / Clinician | Physician (possibly also NP/PA) at a clinic | See pending reports for their patients, view files, add notes, mark reviewed |
| Clinic Staff / Nurse (assumed) | Front-desk or nursing staff | Triage or reassign uploads, help patients with access issues |
| Clinic Administrator | Network or site admin | Manage users, clinics, assignment rules, view audit logs and reports |
| Client IT / EHR team | Owns the EHR integration | Configure and monitor the integration |

## 4. Core User Flows

### 4.1 Patient uploads a lab report
1. Patient signs in to the portal (see FR-1).
2. Patient selects "Upload lab report".
3. Patient attaches one or more files (PDF, JPG, PNG, HEIC) and optionally enters: lab test date, lab name, test type, and a short comment.
4. Patient chooses the doctor or clinic the report is for (or the system assigns one; see Q6).
5. System validates, scans and stores the file, and creates a "Pending review" submission.
6. Patient sees a confirmation and the submission in their history with status "Pending review".

### 4.2 Doctor reviews a report
1. Doctor signs in (staff SSO preferred) and opens their review queue.
2. Doctor opens a submission and views the file(s) in-browser (PDF viewer and image viewer with zoom and rotate).
3. Doctor adds notes: clinical notes (internal) and, optionally, a patient-facing message (see Q8).
4. Doctor marks the submission "Reviewed" (or "Needs follow-up" / "Rejected – unreadable or wrong patient").
5. System writes the document and notes to the EHR (see Section 6) and triggers the patient notification.

### 4.3 Patient is notified
1. When status changes to Reviewed, the patient gets a notification by email and/or SMS (per their preferences).
2. The notification contains **no PHI**: just a message that a report has been reviewed and a link to sign in.
3. Signed in, the patient sees the status and any patient-facing note.

## 5. Functional Requirements

Priority: **M** = Must (v1), **S** = Should, **C** = Could.

### 5.1 Patient Account & Access
| ID | Requirement | Priority |
|---|---|---|
| FR-1 | Patients can sign in securely. Method depends on Q3: either SSO from the existing patient portal / EHR patient identity, or a new account with email/phone verification and MFA. | M |
| FR-2 | Patient identity must be matched to exactly one EHR patient record before uploads are accepted (e.g., invitation link from clinic, or verification with MRN + DOB). | M |
| FR-3 | Patients can manage notification preferences (email, SMS, both). | M |
| FR-4 | Support for proxy/caregiver access (e.g., parent of minor). | C (see Q10) |

### 5.2 Upload
| ID | Requirement | Priority |
|---|---|---|
| FR-5 | Accept PDF, JPEG, PNG and HEIC files. HEIC is converted to JPEG/PDF for viewing. | M |
| FR-6 | Max file size 20 MB per file, up to 10 files per submission (configurable). | M |
| FR-7 | Mobile-friendly upload, including taking a photo directly from the phone camera. | M |
| FR-8 | Multiple images may be combined into one submission (e.g., multi-page report photographed page by page). | S |
| FR-9 | Optional metadata: test date, lab name, test type (free text or picklist), patient comment (max 500 chars). | M |
| FR-10 | All uploads are malware-scanned before they can be viewed by staff; infected files are rejected and the patient is told. | M |
| FR-11 | Validate real file type (magic bytes), not just extension. Reject password-protected or corrupted PDFs with a clear message. | M |
| FR-12 | Patient can delete or replace a submission only while it is "Pending review". | S |
| FR-13 | Patient can view history of their submissions and status. | M |

### 5.3 Review Queue & Doctor Workflow
| ID | Requirement | Priority |
|---|---|---|
| FR-14 | Doctors see a queue of submissions assigned to them, sortable/filterable by date, patient, status and clinic. | M |
| FR-15 | Submissions are assigned via rules: chosen doctor, patient's primary care physician (from EHR), or clinic pool. | M (rule TBC, Q6) |
| FR-16 | Staff with appropriate roles can reassign submissions. | M |
| FR-17 | In-browser viewer for PDF and images (zoom, rotate, page navigation, download if permitted). | M |
| FR-18 | Doctor can add internal clinical notes (free text). | M |
| FR-19 | Doctor can add an optional patient-facing message, kept separate from internal notes. | S (Q8) |
| FR-20 | Statuses: Pending review → In review → Reviewed / Needs follow-up / Rejected. Each status change is timestamped and attributed. | M |
| FR-21 | Doctor can flag a report as urgent/abnormal, which creates a follow-up task (in portal and/or EHR). | S |
| FR-22 | Rejected submissions carry a reason shown to the patient (e.g., "unreadable – please re-upload"). | M |
| FR-23 | Notes, once a submission is Reviewed, are locked. Corrections are made as addenda that keep the original. | M |
| FR-24 | Configurable SLA alerts when submissions stay pending longer than X business days (default 3). | S |

### 5.4 Notifications
| ID | Requirement | Priority |
|---|---|---|
| FR-25 | Notify patient by email and/or SMS when a submission is Reviewed or Rejected. | M |
| FR-26 | Notifications must contain no PHI (no test names, results or diagnosis); link only. | M |
| FR-27 | Upload confirmation notification to patient. | S |
| FR-28 | Optional notification to doctors of new items in their queue (digest, not per item). | C |
| FR-29 | Notification templates are editable by admins and support the client's branding. | S |
| FR-30 | Multi-language templates. | C (Q12) |

### 5.5 Administration & Reporting
| ID | Requirement | Priority |
|---|---|---|
| FR-31 | Admin manages clinics, staff users, roles and assignment rules. | M |
| FR-32 | Role-based access control: patients see only their own data; staff only see patients in their clinic(s) unless granted wider access. | M |
| FR-33 | Full audit log of who viewed, downloaded, annotated or changed every submission. Exportable. | M |
| FR-34 | Operational dashboard: volume of uploads, pending counts, average time-to-review per clinic/doctor. | S |

## 6. EHR Integration

The EHR vendor is unknown, so this section sets out options, not a final design.

### 6.1 Integration Capabilities Needed
| ID | Capability | Priority |
|---|---|---|
| INT-1 | **Patient lookup/matching:** verify a portal patient against the EHR (MRN, demographics). | M |
| INT-2 | **Provider/clinic lookup:** retrieve doctors, clinics and patient's PCP to drive assignment. | S |
| INT-3 | **Document write-back:** store the uploaded lab report in the patient's EHR chart as an external/outside document. | M |
| INT-4 | **Note write-back:** store the doctor's review notes in the EHR, linked to the document. | M |
| INT-5 | **Task/inbox creation:** optionally create the review task in the doctor's native EHR inbox instead of (or as well as) the portal queue. | C |
| INT-6 | **Patient SSO:** use the EHR's patient portal identity if one exists. | C (Q3) |

### 6.2 Candidate Integration Approaches
| Approach | When it fits | Notes |
|---|---|---|
| **HL7 FHIR R4 API** (Patient, Practitioner, DocumentReference, Binary, Communication/Task) | Modern EHRs (Epic, Oracle Health/Cerner, athenahealth, eClinicalWorks, NextGen, etc.) | Preferred. May require vendor app registration / marketplace approval, which can take weeks and cost money. |
| **SMART on FHIR app launch** | If doctors want to review from inside the EHR | Gives in-EHR context launch; reduces context switching. |
| **HL7 v2 messages via interface engine** (e.g., MDM^T02 for documents, ADT for patient data) | Older EHRs or client already runs Mirth/Rhapsody | Needs client interface team involvement. |
| **Vendor proprietary API** | When FHIR write support is limited | Vendor-specific; higher lock-in. |
| **Fallback: manual / batch export** (PDF + notes bundle, SFTP or Direct messaging) | If no API access in v1 timeline | Keeps v1 shippable; staff file documents manually. |

### 6.3 Integration Requirements
- INT-7. Integration failures must not lose data: queue and retry with exponential backoff, plus an admin view of failed syncs and manual resend.
- INT-8. Write-back is idempotent (no duplicate documents on retry).
- INT-9. The portal keeps a reference to the EHR document/note IDs for traceability.
- INT-10. Source of truth: the EHR is authoritative for patient demographics and provider lists; the portal is authoritative for submission workflow state.

## 7. Non-Functional Requirements

### 7.1 Security & Privacy
| ID | Requirement |
|---|---|
| NFR-1 | Comply with HIPAA Privacy and Security Rules (assumed US; see A1). Sign BAAs with all sub-processors (hosting, email, SMS, malware scanning). |
| NFR-2 | Encryption in transit (TLS 1.2+) and at rest (AES-256). Files in private object storage, served only through short-lived signed URLs after authorization. |
| NFR-3 | MFA for all staff accounts; staff SSO via the client's identity provider (e.g., Azure AD/Entra ID, Okta) if available. |
| NFR-4 | Session timeout: 15 min idle for staff, 30 min for patients (configurable). |
| NFR-5 | Least-privilege RBAC; "break-glass" access logged and alerted. |
| NFR-6 | Audit logs tamper-evident and kept at least 6 years. |
| NFR-7 | Annual penetration test plus vulnerability scanning; OWASP ASVS Level 2 as the baseline. |
| NFR-8 | No PHI in logs, URLs, notifications or analytics tools. |

### 7.2 Performance & Scale (assumed sizing; validate per Q2)
| ID | Requirement |
|---|---|
| NFR-9 | Designed for ~10–30 clinics, ~200 staff users, ~100k patients, ~500–2,000 uploads/day, with headroom for 3x growth. |
| NFR-10 | Upload of a 10 MB file completes in under 10 s on a typical 4G connection; page loads under 2 s (p95). |
| NFR-11 | Document viewer renders the first page in under 3 s (p95). |

### 7.3 Availability & Recovery
| ID | Requirement |
|---|---|
| NFR-12 | 99.9% monthly availability for patient upload and staff review. |
| NFR-13 | RPO ≤ 1 hour, RTO ≤ 4 hours. Daily backups, cross-region replication for files. |

### 7.4 Data Retention
| ID | Requirement |
|---|---|
| NFR-14 | Retention follows the client's medical records policy and state law (often 7–10 years for adults, longer for minors). Once filed to the EHR, the portal copy may be purged after a configurable period (see Q11). |

### 7.5 Usability & Accessibility
| ID | Requirement |
|---|---|
| NFR-15 | WCAG 2.1 AA compliance for the patient portal. |
| NFR-16 | Responsive design for mobile, tablet and desktop. Supports latest two versions of major browsers. |
| NFR-17 | Patient-facing text at about an 8th-grade reading level. |

## 8. Data Model (Conceptual)

- **Patient**: portal ID, EHR patient ID/MRN, contact info, notification preferences, linked clinic(s).
- **StaffUser**: ID, role(s), clinic(s), EHR provider ID.
- **Clinic**: ID, name, EHR location/department ID.
- **Submission**: ID, patient, assigned doctor/clinic, status, urgency flag, metadata (test date, lab name, test type, comment), created/updated timestamps, EHR sync status.
- **File**: ID, submission, storage key, MIME type, size, checksum, scan result, EHR document ID.
- **ReviewNote**: ID, submission, author, internal note text, patient-facing message, created at, addendum-of (nullable), EHR note ID.
- **Notification**: ID, recipient, channel, template, status, sent at.
- **AuditEvent**: actor, action, target, timestamp, IP/device.

## 9. Proposed High-Level Architecture (indicative)

- Responsive web front end (patient portal and staff review app, either separate apps or role-based views).
- Backend API service with RBAC and an audit layer.
- Private object storage for files, with a malware-scan pipeline (upload → quarantine → scan → available).
- Workflow/queue service for assignment, SLA timers and EHR sync jobs.
- Integration service (FHIR client and/or HL7 interface-engine connector).
- Notification service (HIPAA-eligible email and SMS providers under BAA).
- Hosting on a HIPAA-eligible cloud (AWS/Azure/GCP) under BAA.

## 10. Assumptions

| ID | Assumption |
|---|---|
| A1 | The client is in the US and subject to HIPAA. If not, swap in the equivalent regime (e.g., GDPR, PIPEDA, local health-data law). |
| A2 | "Lab reports" are outside results the patient already has (e.g., from an external lab or another provider), not results the clinic already gets electronically. |
| A3 | Only existing, registered patients of the network can upload; no anonymous or new-patient uploads. |
| A4 | Doctors want to review in the portal for v1. Review inside the EHR is a later enhancement. |
| A5 | Notifications are email and SMS. No push notifications (no native app). |
| A6 | Uploaded reports are not parsed into structured lab values in v1. They're stored as documents. |
| A7 | The client can provide EHR sandbox access and an integration contact. |
| A8 | English only in v1. |
| A9 | Sizing figures in NFR-9 are estimates for a "mid-size" network. |

## 11. Open Questions for the Client

| # | Question | Why it matters |
|---|---|---|
| Q1 | **Which EHR (vendor and version) do you use, and is it single-instance across all clinics?** Do you have an interface engine or existing FHIR/API access? | Drives the entire integration design, timeline and cost. |
| Q2 | How many clinics, doctors, active patients, and expected uploads per month? | Sizing, cost and SLA. |
| Q3 | Do you already have a patient portal (e.g., MyChart, athenaPatient)? Should this live inside it, extend it, or be standalone? | Could change build vs. configure, and the login approach. |
| Q4 | Which country/states do you operate in? | Regulatory scope (HIPAA, state privacy laws, retention). |
| Q5 | Who are the reviewers: doctors only, or also nurses/NPs/PAs/medical assistants for triage? | Roles and workflow. |
| Q6 | How should uploads be routed: patient's PCP, patient picks, clinic pool, or specialty? What happens when a doctor is on leave? | Assignment rules. |
| Q7 | What is the expected review turnaround, and what should happen with critical/abnormal results? | SLA alerts, escalation, clinical safety and liability. |
| Q8 | Should patients see the doctor's notes, a separate patient-facing message, or only "reviewed" status? (Consider 21st Century Cures Act information-blocking rules.) | Note design and compliance. |
| Q9 | Where in the EHR chart should documents and notes go (document type/category, note type)? | Integration mapping. |
| Q10 | Do you need caregiver/proxy access (minors, elderly patients)? | Identity and access model. |
| Q11 | Should the portal keep copies once filed to the EHR, and for how long? | Retention and storage cost. |
| Q12 | Do you need languages other than English? | Localization scope. |
| Q13 | Branding requirements, and a custom domain? | UI and setup. |
| Q14 | Staff identity provider for SSO? | Staff authentication. |
| Q15 | Target launch date, budget range and pilot clinic(s)? | Phasing and planning. |
| Q16 | Hosting preference or existing cloud contracts (AWS/Azure/GCP), and IT/security review requirements? | Architecture and procurement. |

## 12. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| EHR vendor API access is slow or costly to get (app approval, fees) | Delays the integration | Confirm vendor early (Q1). Plan the manual/batch fallback for v1. |
| Uploaded report belongs to the wrong patient | Patient safety and privacy incident | Strong identity matching. Doctor confirms patient name/DOB on the report before marking reviewed. "Wrong patient" rejection path. |
| Abnormal results not acted on promptly | Clinical and liability risk | Urgent flag, SLA alerts, escalation rules (Q7). Clear patient messaging that the portal is not for emergencies. |
| Poor-quality photos | Unreadable reports, rework | Capture guidance in the UI, image-quality hints, easy re-upload request. |
| Low doctor adoption (another inbox to check) | Backlog builds up | Queue digests. Consider EHR inbox integration (INT-5) or SMART launch in a later phase. |

## 13. Suggested Phasing

- **Phase 0: Discovery (2–3 weeks):** answer open questions, confirm EHR integration path, security review, UX wireframes.
- **Phase 1: MVP / Pilot (1–2 clinics):** patient login and upload, malware scan, review queue, notes, status, email/SMS notifications, audit log, EHR document + note write-back (or manual fallback).
- **Phase 2: Network rollout:** assignment rules, SLA alerts, dashboard, admin tooling, staff SSO, full EHR sync monitoring.
- **Phase 3: Enhancements:** in-EHR review (SMART on FHIR / inbox tasks), proxy access, multi-language, OCR/structured extraction, native app or push notifications.

## 14. Acceptance Criteria (MVP, high level)

1. A verified patient can upload a multi-page PDF and 3 phone photos from a mobile browser, and see the submission as "Pending review".
2. An infected or non-supported file is rejected with a clear message and never shown to staff.
3. The assigned doctor sees the submission in their queue, views all files, adds a note and marks it Reviewed.
4. Within 5 minutes, the patient gets an email/SMS with no PHI and can sign in to see the reviewed status.
5. The document and note appear in the correct patient chart in the EHR sandbox (or the fallback export is produced), with no duplicates after a forced retry.
6. The audit log records every view, note and status change with user and timestamp.
7. A staff user from Clinic A can't access a submission belonging only to Clinic B.

---
*This draft is based on a short verbal brief. Treat every requirement as provisional until the open questions in Section 11 are answered.*
