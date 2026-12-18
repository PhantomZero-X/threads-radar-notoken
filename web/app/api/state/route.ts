import { NextResponse } from "next/server";
import { getState } from "@/lib/data";
export const dynamic = "force-dynamic";
export async function GET() {
  return NextResponse.json(await getState(), {
    headers: { "cache-control": "no-store" },
  });
}
