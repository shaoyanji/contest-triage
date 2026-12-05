"use server";

import { revalidatePath } from "next/cache";

import { apiTry } from "@/lib/api";
import type { Candidate, CandidateStatus } from "@/lib/types";

export async function setCandidateStatus(scanId: string, candidateId: string, status: CandidateStatus) {
  const r = await apiTry<Candidate>(`/v1/candidates/${candidateId}`, {
    method: "PATCH",
    body: JSON.stringify({ status }),
  });
  revalidatePath(`/scans/${scanId}`);
  return r;
}

export async function saveNotes(scanId: string, candidateId: string, notes: string) {
  const r = await apiTry<Candidate>(`/v1/candidates/${candidateId}`, {
    method: "PATCH",
    body: JSON.stringify({ notes }),
  });
  revalidatePath(`/scans/${scanId}`);
  return r;
}

export async function generatePoc(scanId: string, candidateId: string) {
  return apiTry<{ filename: string; language: string; content: string; candidate: Candidate }>(`/v1/scans/${scanId}/poc`, {
    method: "POST",
    body: JSON.stringify({ candidate_id: candidateId }),
  });
}
