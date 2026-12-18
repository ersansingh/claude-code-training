# Requirements Document: Gym Class Booking Mobile App

| Field | Value |
|---|---|
| Document version | 0.1 (Draft) |
| Date | 2026-12-17 |
| Status | Draft for stakeholder review |
| Target launch | ~mid-April 2027 (4 months from today) |
| Client | Multi-location gym chain (12 locations) |

---

## 1. Overview

### 1.1 Purpose
This document sets out the business and functional requirements for a mobile app that lets gym members book group fitness classes, check their membership status, get class reminders and join waitlists for full classes. It also covers a staff-facing tool that front-desk staff use to manage class schedules and see who is booked.

### 1.2 Background
The gym chain runs 12 locations. Today, class booking is assumed to be handled manually or through a mix of tools (to be confirmed). The chain wants one branded mobile experience for members and a central way for staff to manage classes at every location.

### 1.3 Goals
- G1: Members can find and book a class in under 30 seconds from opening the app.
- G2: Fewer no-shows, through reminders and easy cancellation.
- G3: Higher class fill rates, with waitlists that automatically fill freed spots.
- G4: Less front-desk time spent on phone and walk-in booking requests.
- G5: Launch in production within 4 months.

### 1.4 Success Metrics (proposed, targets to be confirmed)
| Metric | Target (first 3 months after launch) |
|---|---|
| Members who have installed and logged in | 40% of active members |
| Share of class bookings made via the app | 70% |
| No-show rate | 20% lower than the pre-launch baseline |
| Average class fill rate | +10 percentage points |
| App store rating | 4.3 or higher |
| Crash-free sessions | 99.5% or higher |

---

## 2. Scope

### 2.1 In Scope (MVP / Launch)
1. Member mobile app (iOS and Android)
   - Account sign-in linked to an existing membership
   - Browse class schedule across all 12 locations
   - Book and cancel classes
   - Join and leave waitlists; automatic promotion from the waitlist
   - View membership status (plan, expiry, status, class entitlements)
   - Push notification reminders before class
   - "My bookings" (upcoming and past)
2. Staff tool (web app, usable on the front-desk computer or a tablet)
   - Create, edit and cancel class sessions and recurring schedules
   - Manage instructors, rooms and capacities
   - View booking rosters and waitlists for each class
   - Check members in or mark them as no-shows
   - Book or cancel on a member's behalf
3. Back-end services, admin roles and integration with the existing membership system

### 2.2 Out of Scope (Launch)
- In-app purchase of memberships, class packs or payments
- Personal trainer (1:1) appointment booking
- Workout tracking, wearables integration, nutrition
- Social features (friends, sharing, leaderboards)
- Chat or messaging with instructors
- Door access or QR entry hardware integration (QR check-in may be considered; see open questions)
- Multi-language support (English only at launch, assumed)
- Marketing CMS and promotions engine

### 2.3 Future Considerations (Post-Launch)
- Payments for drop-in classes and class packs
- Self-service QR check-in at the studio
- Instructor-facing app
- Favourite classes and instructors, recommended classes
- Analytics dashboard for head office
- Apple Wallet / Google Wallet membership card

---

## 3. Stakeholders and Users

### 3.1 Stakeholders
| Stakeholder | Interest |
|---|---|
| Head office / Operations | Fill rates, member retention, consistency across locations |
| Location managers | Schedule control, staff efficiency |
| Front-desk staff | Simple tools, fewer manual bookings |
| Instructors | Accurate rosters, cancellation notice |
| Members | Easy, reliable booking |
| IT / Membership system owner | Integration, data security |

### 3.2 User Roles
| Role | Description | Platform |
|---|---|---|
| Member | Active (or lapsed) gym member | Mobile app |
| Front-desk staff | Works at one or more locations | Staff web tool |
| Location manager | Manages a location's schedule and staff | Staff web tool |
| Head-office admin | Full access across all locations, configuration | Staff web tool |

### 3.3 Personas
- **Priya, busy professional member (32):** Books 3 to 4 early-morning classes a week. Popular classes fill up fast, so she relies on waitlists. Wants reminders so she doesn't forget to cancel.
- **Marcus, front-desk staff (24):** Handles check-ins and phone calls during peak hours. Needs to see today's rosters at a glance and fix booking problems quickly.
- **Elena, location manager (41):** Builds the weekly timetable, covers instructor absences and needs to cancel or reschedule classes and tell members.

---

## 4. User Stories

### Member
- US-01: As a member, I want to log in with my gym membership details so that my bookings are linked to my membership.
- US-02: As a member, I want to browse classes by location, date, class type and instructor so that I can find a class that suits me.
- US-03: As a member, I want to book a class in one or two taps so that I can secure my spot quickly.
- US-04: As a member, I want to cancel a booking so that someone else can take my spot.
- US-05: As a member, I want to join a waitlist when a class is full so that I can get a spot if one opens up.
- US-06: As a member, I want to be told when I'm moved off the waitlist into the class so that I know I'm booked.
- US-07: As a member, I want a reminder before my class so that I don't miss it.
- US-08: As a member, I want to see my membership status, plan and expiry date so that I know whether I can book.
- US-09: As a member, I want to see my upcoming and past bookings so that I can plan my week.
- US-10: As a member, I want to be told if a class I booked is cancelled or changed.
- US-11: As a member, I want to add a booked class to my phone calendar.

### Staff
- US-20: As a location manager, I want to create recurring class schedules so that I don't have to enter each session by hand.
- US-21: As staff, I want to edit a single class session (time, instructor, room, capacity) so that I can handle changes.
- US-22: As staff, I want to cancel a class and have booked members notified automatically.
- US-23: As front-desk staff, I want to see the roster and waitlist for any class so that I know who's coming.
- US-24: As front-desk staff, I want to check members in and mark no-shows.
- US-25: As front-desk staff, I want to book or cancel on a member's behalf (for example, by phone).
- US-26: As a head-office admin, I want to set booking rules (booking window, cancellation cutoff, limits) centrally.

---

## 5. Functional Requirements

Priority key: **M** = Must have (launch), **S** = Should have (launch if possible), **C** = Could have (post-launch).

### 5.1 Authentication and Account
| ID | Requirement | Priority |
|---|---|---|
| FR-AUTH-01 | Members sign in with an email (or membership number) and password, verified against the membership system. | M |
| FR-AUTH-02 | First-time activation: a member enters their membership number plus email or date of birth, gets a verification code by email or SMS, then sets a password. | M |
| FR-AUTH-03 | Password reset by email. | M |
| FR-AUTH-04 | Biometric unlock (Face ID / fingerprint) after the first login. | S |
| FR-AUTH-05 | Sessions stay active for 30 days unless the member logs out. | M |
| FR-AUTH-06 | Staff sign in to the staff tool with individual accounts (no shared logins); SSO if the chain uses Microsoft 365 or Google Workspace. | M |
| FR-AUTH-07 | Role-based access: staff only see and manage locations they are assigned to; head-office admins see all. | M |
| FR-AUTH-08 | Members can request account deletion in the app. (Required by Apple App Store policy.) | M |

### 5.2 Membership Status
| ID | Requirement | Priority |
|---|---|---|
| FR-MEM-01 | Show membership plan name, status (Active, Frozen, Expired, Suspended), start date and renewal or expiry date. | M |
| FR-MEM-02 | Show the member's home location and which locations they can access (based on plan). | M |
| FR-MEM-03 | Show class entitlement where relevant (for example, "8 of 12 classes left this month" or "Unlimited"). | M |
| FR-MEM-04 | Show a digital membership card (name, photo if available, member number, barcode/QR). | S |
| FR-MEM-05 | Membership data refreshes from the source system at least every 15 minutes, and immediately when the member opens the membership screen. | M |
| FR-MEM-06 | Members with Frozen, Expired or Suspended status cannot book; the app explains why and gives contact details for the front desk. | M |

### 5.3 Class Schedule and Discovery
| ID | Requirement | Priority |
|---|---|---|
| FR-SCH-01 | Show the class schedule for a selected location, defaulting to the member's home location. | M |
| FR-SCH-02 | Show at least 14 days ahead (set by the booking window; see FR-BK-02). | M |
| FR-SCH-03 | Filter by location, date, time of day, class type and instructor. | M |
| FR-SCH-04 | Each class shows: name, type, start and end time, location, room, instructor, spots left (or "Full, X on waitlist") and a short description. | M |
| FR-SCH-05 | Class detail view with a longer description, intensity level, what to bring and an instructor bio. | S |
| FR-SCH-06 | Show cancelled classes clearly marked as cancelled (not hidden) for 24 hours after cancellation. | S |
| FR-SCH-07 | Members can save favourite locations. | C |

### 5.4 Booking and Cancellation
| ID | Requirement | Priority |
|---|---|---|
| FR-BK-01 | Members with an Active status and valid entitlement can book a class that has spots free. | M |
| FR-BK-02 | Booking opens a configurable number of days before class (default: 7 days) and closes a configurable number of minutes before start (default: 15 minutes). | M |
| FR-BK-03 | The system must never overbook: capacity checks must be atomic so that two members can't take the last spot at the same time. | M |
| FR-BK-04 | Members can't book two classes that overlap in time. | M |
| FR-BK-05 | Configurable limit on active future bookings per member (default: 10). | S |
| FR-BK-06 | Booking confirmation is shown on screen straight away and sent as a push notification (and optionally email). | M |
| FR-BK-07 | Members can cancel up to the start time. Cancellations made after the cutoff (default: 4 hours before class) are recorded as late cancellations. | M |
| FR-BK-08 | Late cancellations and no-shows are counted per member. Penalties (for example, a temporary booking ban after 3 no-shows in 30 days) are configurable and **off by default**. | S |
| FR-BK-09 | Booking uses up a class credit for plans with limits; on-time cancellation gives the credit back. | M |
| FR-BK-10 | "Add to calendar" option for booked classes (device calendar). | S |
| FR-BK-11 | My Bookings screen shows upcoming bookings, waitlist positions and the last 90 days of history with attendance status. | M |

### 5.5 Waitlist
| ID | Requirement | Priority |
|---|---|---|
| FR-WL-01 | When a class is full, members can join its waitlist. | M |
| FR-WL-02 | The waitlist is first-come, first-served; members can see their position. | M |
| FR-WL-03 | Configurable maximum waitlist size per class (default: 10). | M |
| FR-WL-04 | When a spot opens, the first eligible member on the waitlist is **automatically booked** and notified by push (and email). | M |
| FR-WL-05 | Automatic promotion stops a configurable time before class (default: 2 hours). After that, freed spots are released to everyone and waitlisted members get a "spot available" alert (first to book gets it). | M |
| FR-WL-06 | Promotion skips members who are no longer eligible (membership not active, out of credits or a time clash) and moves to the next person. | M |
| FR-WL-07 | Members can leave a waitlist at any time. | M |
| FR-WL-08 | Waitlisted members who aren't promoted are told when the waitlist closes. | S |
| FR-WL-09 | A member promoted from the waitlist inside the late-cancellation window can cancel without a late-cancellation penalty if they cancel within 30 minutes of promotion. | S |

### 5.6 Notifications and Reminders
| ID | Requirement | Priority |
|---|---|---|
| FR-NOT-01 | Push reminder before each booked class; default 2 hours before. Members can change this (Off, 30 min, 1 hr, 2 hr, 24 hr). | M |
| FR-NOT-02 | Push notifications for: booking confirmed, booking cancelled, waitlist promotion, class cancelled by gym, class changed (time, instructor or room). | M |
| FR-NOT-03 | Class cancellations and changes by the gym also go out by email (and SMS if the budget allows). | M |
| FR-NOT-04 | Members can manage notification preferences in the app, except for essential service messages (class cancelled, waitlist promotion). | M |
| FR-NOT-05 | Notifications deep-link to the relevant class or booking screen. | S |
| FR-NOT-06 | Reminders are sent in the gym location's local time zone. | M |

### 5.7 Staff Tool: Schedule Management
| ID | Requirement | Priority |
|---|---|---|
| FR-ST-01 | Manage class types (name, description, default duration, default capacity, intensity, image). | M |
| FR-ST-02 | Manage instructors (name, bio, photo, locations). | M |
| FR-ST-03 | Manage rooms or studios per location, with a maximum capacity. | M |
| FR-ST-04 | Create recurring classes (for example, "Spin, Mon/Wed/Fri 06:30, Studio 2, Instructor A, capacity 20") with a start date and an optional end date. | M |
| FR-ST-05 | Edit one session or "this and all future sessions" of a recurring class. | M |
| FR-ST-06 | Stop staff from lowering capacity below the current number of bookings without a warning and a decision on who to remove. | M |
| FR-ST-07 | Cancel a session with a required reason; all booked and waitlisted members are notified automatically and credits are returned. | M |
| FR-ST-08 | Substitute an instructor; booked members are notified (configurable). | S |
| FR-ST-09 | Warn about room or instructor double-booking. | S |
| FR-ST-10 | Copy a week's schedule to another week or location. | C |
| FR-ST-11 | Bulk import of the initial schedule (CSV) for launch. | S |

### 5.8 Staff Tool: Rosters and Check-in
| ID | Requirement | Priority |
|---|---|---|
| FR-RO-01 | "Today" view per location listing all classes with booked / capacity / waitlist counts. | M |
| FR-RO-02 | Class roster shows each booked member's name, photo (if available), member number and booking time, plus a separate waitlist list. | M |
| FR-RO-03 | Staff can check members in and mark no-shows; any booking not checked in by a configurable time after class start (default: 15 minutes) is automatically marked as a no-show. | M |
| FR-RO-04 | Staff can search for a member and book, cancel or add them to the waitlist on their behalf, with the action recorded against the staff member. | M |
| FR-RO-05 | Staff can override capacity by a small amount (for example, +2) with a reason. | S |
| FR-RO-06 | Print or export a roster (PDF or CSV). | S |
| FR-RO-07 | Basic reports: attendance, fill rate, no-show rate per class, instructor and location for a date range (CSV export). | S |

### 5.9 Configuration and Administration
| ID | Requirement | Priority |
|---|---|---|
| FR-ADM-01 | Head-office admins can set booking rules globally, with per-location overrides: booking window, booking cutoff, cancellation cutoff, waitlist size, promotion cutoff, booking limits and no-show penalties. | M |
| FR-ADM-02 | Manage staff accounts and roles (Front-desk, Location manager, Admin) and location assignments. | M |
| FR-ADM-03 | Audit log of all staff actions on schedules and bookings (who, what, when). | M |
| FR-ADM-04 | Location details: name, address, opening hours, phone, time zone. | M |

---

## 6. Business Rules (Summary of Defaults)

All defaults can be configured by head-office admins.

| Rule | Default |
|---|---|
| Booking window opens | 7 days before class |
| Booking closes | 15 minutes before start |
| Late-cancellation cutoff | 4 hours before start |
| Max active future bookings | 10 per member |
| Overlapping bookings | Not allowed |
| Waitlist max size | 10 per class |
| Waitlist auto-promotion stops | 2 hours before start |
| Auto no-show marking | 15 minutes after start if not checked in |
| No-show penalties | Off |
| Default reminder | 2 hours before class |
| Cross-location booking | Allowed if the member's plan includes that location |

---

## 7. Non-Functional Requirements

### 7.1 Platforms
| ID | Requirement |
|---|---|
| NFR-PL-01 | Member app on iOS (latest two major versions, iOS 17+) and Android (Android 10+). |
| NFR-PL-02 | Cross-platform framework (for example, React Native or Flutter) recommended to meet the 4-month timeline. |
| NFR-PL-03 | Staff tool is a responsive web app supporting the latest Chrome, Edge and Safari, on desktop and tablet (iPad size and up). |

### 7.2 Performance and Scalability
| ID | Requirement |
|---|---|
| NFR-PF-01 | Schedule screens load in 2 seconds or less (95th percentile) on a 4G connection. |
| NFR-PF-02 | Booking and cancellation API calls respond in 1 second or less (95th percentile). |
| NFR-PF-03 | Handle peak load when a booking window opens (assumed up to 2,000 concurrent users and 50 bookings per second) with no overbooking. |
| NFR-PF-04 | Waitlist promotion happens within 60 seconds of a spot being freed. |
| NFR-PF-05 | Reminders are delivered within 5 minutes of the scheduled time. |

### 7.3 Availability and Reliability
| ID | Requirement |
|---|---|
| NFR-AV-01 | 99.5% monthly uptime for member and staff services, excluding planned maintenance. |
| NFR-AV-02 | Planned maintenance happens outside opening hours, with 48 hours' notice to staff. |
| NFR-AV-03 | Daily backups, 30-day retention; RPO of 24 hours or less, RTO of 4 hours or less. |
| NFR-AV-04 | If the membership system is unavailable, the app shows the last known status and still allows booking for members whose last known status was Active (assumed; to be confirmed). |

### 7.4 Security and Privacy
| ID | Requirement |
|---|---|
| NFR-SEC-01 | All traffic encrypted with TLS 1.2+; personal data encrypted at rest. |
| NFR-SEC-02 | Passwords hashed with a modern algorithm (for example, bcrypt or Argon2); login rate limiting and account lockout. |
| NFR-SEC-03 | Role-based access control enforced on the server for every staff action. |
| NFR-SEC-04 | Compliance with the applicable data protection law (for example, GDPR / UK GDPR / CCPA, depending on where the chain operates): privacy policy, consent for marketing notifications, data export and deletion on request. |
| NFR-SEC-05 | Minimal personal data is held in the app; no health or payment data at launch. |
| NFR-SEC-06 | Security testing (OWASP Mobile Top 10 / web Top 10) and a penetration test before launch. |

### 7.5 Usability and Accessibility
| ID | Requirement |
|---|---|
| NFR-UX-01 | Meets WCAG 2.1 AA (staff tool) and platform accessibility guidelines (screen readers, dynamic text size, contrast). |
| NFR-UX-02 | Booking a class takes no more than 3 taps from the schedule screen. |
| NFR-UX-03 | Uses the gym chain's brand (logo, colours, fonts). |
| NFR-UX-04 | Clear error messages that explain why an action is blocked and what the member can do. |

### 7.6 Observability and Support
| ID | Requirement |
|---|---|
| NFR-OB-01 | Crash reporting and analytics (for example, Firebase Crashlytics / Sentry) with no personal data in event payloads. |
| NFR-OB-02 | Alerts for service outages, failed integration syncs and failed notification sends. |
| NFR-OB-03 | Staff tool shows the time of the last successful sync with the membership system. |

---

## 8. Integrations

| System | Purpose | Direction | Notes |
|---|---|---|---|
| Existing membership / gym management system | Member identity, plan, status, entitlements, locations | Read (and possibly write attendance) | **Critical dependency. System and API availability unknown; see open questions.** |
| Push notification services (APNs, FCM) | Reminders and alerts | Outbound | |
| Email provider (for example, SendGrid, Amazon SES) | Account emails, cancellation notices | Outbound | |
| SMS provider (for example, Twilio) | Verification codes, urgent notices (optional) | Outbound | Cost per message |
| Staff identity provider (Microsoft Entra ID / Google) | Staff SSO | Inbound | If available |
| Device calendar | Add class to calendar | On device | |

---

## 9. Data Requirements (Key Entities)

| Entity | Key attributes |
|---|---|
| Member | id, external membership id, name, email, phone, photo, home location, notification preferences |
| Membership (synced) | plan, status, start/end dates, allowed locations, class entitlement, credits used |
| Location | id, name, address, time zone, opening hours, contact |
| Room | id, location, name, max capacity |
| Instructor | id, name, bio, photo, locations |
| Class type | id, name, description, duration, intensity, default capacity |
| Class schedule (recurring rule) | class type, location, room, instructor, days, time, capacity, start/end dates |
| Class session | id, schedule rule, date/time, room, instructor, capacity, status (scheduled/cancelled), cancellation reason |
| Booking | id, member, session, status (booked/cancelled/late-cancelled/attended/no-show), created by (member/staff), timestamps |
| Waitlist entry | id, member, session, position, status (waiting/promoted/expired/left), timestamps |
| Staff user | id, name, email, role, assigned locations |
| Audit log | actor, action, entity, before/after, timestamp |

**Data retention (proposed):** bookings and attendance kept for 2 years; audit logs for 1 year; deleted member accounts anonymised within 30 days.

---

## 10. Key User Flows

### 10.1 Book a Class
1. Member opens the app and goes to Schedule (home location by default).
2. Filters by date or class type and selects a class.
3. Taps **Book**. The system checks status, entitlement, overlaps, limits and capacity.
4. On success, a confirmation appears and a reminder is scheduled.
5. On failure, the reason is shown (for example, "Class is full. Join waitlist?").

### 10.2 Waitlist Promotion
1. A booked member cancels, or staff increase capacity.
2. The system finds the first eligible waitlisted member (if more than 2 hours before class).
3. Books them automatically, uses a credit and sends a push notification and email.
4. If nobody is eligible, or it is inside 2 hours, the spot opens to everyone and waitlisted members get a "spot available" alert.

### 10.3 Staff Cancels a Class
1. Location manager opens the session and selects **Cancel class** and enters a reason.
2. The system cancels all bookings and waitlist entries and returns credits.
3. Push notifications and emails are sent to all affected members.
4. The session shows as Cancelled in the app.

---

## 11. Acceptance Criteria (Selected)

**AC-1: Booking a class with spots free**
- Given an Active member with credits and no overlapping booking
- When they book a class with at least one free spot inside the booking window
- Then the booking is confirmed, spots left goes down by 1, a credit is used and a reminder is scheduled.

**AC-2: No overbooking under concurrency**
- Given a class with 1 spot left
- When 2 members book at the same moment
- Then exactly one booking succeeds and the other member is offered the waitlist.

**AC-3: Automatic waitlist promotion**
- Given a full class with members A (position 1) and B (position 2) on the waitlist, more than 2 hours before start
- When a booked member cancels
- Then A is booked within 60 seconds and notified, and B moves to position 1.

**AC-4: Ineligible member skipped**
- Given waitlist member A's membership has expired
- When a spot opens
- Then A is skipped and removed from the waitlist with a notification, and B is promoted.

**AC-5: Blocked membership**
- Given a member whose status is Frozen
- When they try to book
- Then booking is blocked and the app shows the reason and front-desk contact details.

**AC-6: Reminder**
- Given a member with the default reminder setting and a booking at 18:00 local time
- Then a push reminder is delivered between 16:00 and 16:05 local time.

**AC-7: Staff class cancellation**
- Given a session with 15 bookings and 3 waitlisted members
- When staff cancel it with a reason
- Then all 18 members are notified by push and email within 5 minutes, credits are returned and the session shows as Cancelled.

**AC-8: Role restriction**
- Given a front-desk staff user assigned to Location 3
- When they try to view or edit Location 5's schedule
- Then access is denied.

---

## 12. Assumptions

| # | Assumption |
|---|---|
| A1 | The chain already has a membership / gym management system that is the source of truth for members and memberships, and it has an API (or data export) we can integrate with. |
| A2 | Payments and membership sales stay outside the app at launch. |
| A3 | All 12 locations are in one country, use one language (English) and share one set of booking rules (with optional per-location overrides). |
| A4 | Members can book at any location their plan allows. |
| A5 | Class schedules are currently kept in another system or on paper and will be entered or imported into the new staff tool before launch; the new tool becomes the source of truth for schedules. |
| A6 | Roughly 10,000 to 25,000 active members across the chain, and roughly 1,500 to 3,000 class sessions per month (to be confirmed). |
| A7 | Front-desk staff have a computer or tablet with a reliable internet connection. |
| A8 | The chain will provide brand assets, class descriptions and instructor bios. |
| A9 | The app is published under the gym chain's own Apple and Google developer accounts. |

---

## 13. Constraints

- **Timeline:** Production launch in 4 months (around mid-April 2027), including app store review (allow 1 to 2 weeks).
- **Integration:** Scope and effort depend heavily on the existing membership system's API.
- **Budget:** Not provided; SMS and third-party services will add running costs.

---

## 14. Risks

| # | Risk | Impact | Likelihood | Mitigation |
|---|---|---|---|---|
| R1 | Membership system has no usable API or limited access | High | Medium | Investigate in week 1; fallback of scheduled file import; vendor engagement early |
| R2 | 4-month timeline is tight for two apps plus a staff tool plus integration | High | Medium | Strict MVP; cross-platform framework; "Should" items cut first; phased rollout |
| R3 | App store rejection delays launch | Medium | Low | Follow guidelines (account deletion, privacy labels); submit early for review |
| R4 | Peak demand when booking windows open causes slowness or overbooking | High | Medium | Atomic capacity checks; load testing; staggered window opening |
| R5 | Low member adoption | Medium | Medium | In-gym marketing, staff onboarding, QR codes at front desks |
| R6 | Staff resistance or errors with the new tool | Medium | Medium | Training, pilot location, quick-reference guides |
| R7 | Data quality problems in membership data (duplicates, missing emails) | Medium | Medium | Data audit before launch; front-desk process for fixing records |

---

## 15. Proposed Delivery Plan (4 Months)

| Phase | Weeks | Main work |
|---|---|---|
| 0. Discovery | 1–2 | Confirm open questions, membership system integration spike, UX wireframes, architecture |
| 1. Foundations | 3–6 | Back end, auth, membership sync, data model, staff schedule management, design system |
| 2. Core features | 7–11 | Booking, cancellation, waitlist, notifications, rosters and check-in, member app screens |
| 3. Hardening | 12–14 | QA, load and security testing, accessibility, schedule data import, UAT with staff |
| 4. Pilot | 14–15 | Soft launch at 1 or 2 locations; app store submission |
| 5. Launch | 16–17 | Rollout to all 12 locations; hypercare |

---

## 16. Open Questions

| # | Question | Owner |
|---|---|---|
| Q1 | Which membership / gym management system do you use today, and does it have an API? Is there any existing booking system we're replacing? | Client IT |
| Q2 | Can members book at any location, or only their home location? Does it depend on the plan? | Operations |
| Q3 | Do any plans limit the number of classes (credits), or are all plans unlimited? Are some classes premium (extra cost)? | Operations |
| Q4 | What are your preferred booking rules: how far ahead booking opens, cancellation cutoff, and whether no-show penalties should apply? | Operations |
| Q5 | Should waitlist promotion be automatic (proposed) or should members be offered the spot and have to confirm? | Operations |
| Q6 | How do members check in today (card scan, front desk, door access)? Do you want QR check-in in the app? | Operations |
| Q7 | Roughly how many active members and weekly classes do you have, and what are the peak times? | Operations |
| Q8 | Which countries or states are the gyms in (for data protection law and time zones)? Any languages other than English? | Legal / Operations |
| Q9 | Should instructors have their own access to see rosters? | Operations |
| Q10 | Are SMS notifications wanted, given the per-message cost? | Marketing / Finance |
| Q11 | Is the 4-month date fixed (for example, tied to a New Year or marketing campaign), and is a phased rollout acceptable? | Leadership |
| Q12 | Do you have brand guidelines and Apple / Google developer accounts? | Marketing / IT |
| Q13 | Do you need reporting for head office at launch, or can it come later? | Leadership |

---

## 17. Glossary

| Term | Meaning |
|---|---|
| Class session | A single occurrence of a class at a specific date, time and room |
| Class credit | A unit of entitlement used when booking on a plan with limited classes |
| Late cancellation | A cancellation made after the cancellation cutoff |
| No-show | A booked member who did not check in |
| Waitlist promotion | Automatically moving a waitlisted member into a freed spot |
| MVP | Minimum viable product: the feature set needed for launch |
