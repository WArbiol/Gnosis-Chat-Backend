-- =============================================================
-- Migration 007: Add preferred_locale column to public.users
-- Run in Supabase SQL Editor (Dashboard > SQL Editor)
-- NULL = automatic detection from system/browser locale
-- =============================================================

ALTER TABLE public.users
  ADD COLUMN IF NOT EXISTS preferred_locale TEXT NULL;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'chk_users_preferred_locale'
  ) THEN
    ALTER TABLE public.users
      ADD CONSTRAINT chk_users_preferred_locale
      CHECK (preferred_locale IS NULL OR preferred_locale IN ('pt', 'es', 'en'));
  END IF;
END $$;
