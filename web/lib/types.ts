export interface Media { kind: "image" | "video"; url: string; poster: string | null; width: number | null; height: number | null; }
export interface Post { code: string; username: string; text: string; url: string; taken_at: number; likes: number; replies: number; reposts: number; quotes: number; first_seen: number; velocity?: number; keywords: string[]; media: Media[]; }
export interface Keyword { keyword: string; gathered: number; new_count: number; engagement: number; newest_ts: number; status: string; ts: number; }
export interface Rising { term: string; recent: number; baseline: number; ratio: number; }
export interface Alert { id: number; ts: number; kind: string; keyword: string; message: string; }
export interface RadarState { last_cycle: number; last_status: string; total_posts: number; keywords: Keyword[]; rising: Rising[]; alerts: Alert[]; surging: Post[]; posts: Post[]; generated_at?: number; }
