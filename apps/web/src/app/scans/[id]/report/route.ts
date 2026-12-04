import { api } from "@/lib/api";

export async function GET(_: Request, ctx: RouteContext<"/scans/[id]/report">) {
  const { id } = await ctx.params;
  const res = await api(`/v1/scans/${id}/report`);
  if (!res.ok) {
    return new Response(await res.text(), {
      status: res.status,
      headers: { "Content-Type": res.headers.get("Content-Type") ?? "text/plain; charset=utf-8" },
    });
  }
  return new Response(await res.text(), {
    status: res.status,
    headers: {
      "Content-Type": "text/markdown; charset=utf-8",
      "Content-Disposition": `attachment; filename="triage-${id.slice(0, 8)}.md"`,
    },
  });
}
