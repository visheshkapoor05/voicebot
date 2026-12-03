-- Dhinchak Pooja web app: calls, their turns, and call recordings.
-- Paste this whole file into Supabase > SQL Editor > New query, and run it once.
-- Every row belongs to the signed-in user who created it; row-level security makes sure nobody
-- else can read or change it, even with the public anon key.

create table if not exists public.calls (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null default auth.uid() references auth.users (id) on delete cascade,
  created_at timestamptz not null default now(),
  mode text not null check (mode in ('browser', 'phone')),
  agent text,
  stt text,
  llm text,
  tts text,
  voice text,
  duration_s numeric,
  turns_count int not null default 0,
  cost_inr numeric,
  median_latency_ms numeric,
  outcome text,
  notes jsonb,
  recording_path text
);

create table if not exists public.turns (
  id bigint generated always as identity primary key,
  call_id uuid not null references public.calls (id) on delete cascade,
  user_id uuid not null default auth.uid() references auth.users (id) on delete cascade,
  idx int not null,
  caller text,
  bot text,
  stt_ms numeric,
  llm_ms numeric,
  tts_ms numeric,
  total_ms numeric,
  cost_inr numeric,
  metrics jsonb
);

create index if not exists calls_user_created on public.calls (user_id, created_at desc);
create index if not exists turns_call on public.turns (call_id, idx);

alter table public.calls enable row level security;
alter table public.turns enable row level security;

drop policy if exists "own calls" on public.calls;
create policy "own calls" on public.calls for all to authenticated
  using (user_id = auth.uid()) with check (user_id = auth.uid());

drop policy if exists "own turns" on public.turns;
create policy "own turns" on public.turns for all to authenticated
  using (user_id = auth.uid()) with check (user_id = auth.uid());

-- Recordings: a private bucket; each user can only touch files under a folder named after their id.
insert into storage.buckets (id, name, public)
values ('recordings', 'recordings', false)
on conflict (id) do nothing;

drop policy if exists "own recordings read" on storage.objects;
create policy "own recordings read" on storage.objects for select to authenticated
  using (bucket_id = 'recordings' and (storage.foldername(name))[1] = auth.uid()::text);

drop policy if exists "own recordings write" on storage.objects;
create policy "own recordings write" on storage.objects for insert to authenticated
  with check (bucket_id = 'recordings' and (storage.foldername(name))[1] = auth.uid()::text);

drop policy if exists "own recordings delete" on storage.objects;
create policy "own recordings delete" on storage.objects for delete to authenticated
  using (bucket_id = 'recordings' and (storage.foldername(name))[1] = auth.uid()::text);
