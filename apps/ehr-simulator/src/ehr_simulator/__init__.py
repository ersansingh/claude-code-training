"""Stand-in EHR (HLSA component C-08): synthetic patients, access rules and fault switches.

It meets the discharge summary service over HTTP only and shares no code with it, so that one
mistake cannot hide in both. It never runs in prod. The API and the switches come with T-213 and T-214.

Implements: T-202, NFR-19
"""

__version__ = "0.1.0"
