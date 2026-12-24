-- Price-lock promo codes + the private AKLILOYAL code for 27 loyal clients:
-- orders placed until 2027-01-31 are priced at the pre-January-2027 prices.
-- Rollback: UPDATE promo_codes SET is_active = false WHERE code = 'AKLILOYAL';
ALTER TABLE public.promo_codes ADD COLUMN IF NOT EXISTS locked_prices jsonb;
COMMENT ON COLUMN public.promo_codes.locked_prices IS 'For discount_type price_lock: macro_price values the order is priced at (same keys), plus optional free_delivery_from.';

INSERT INTO public.promo_codes
  (code, description, discount_type, discount_value, scope, user_id, start_date, end_date, is_active, waives_delivery, locked_prices)
SELECT 'AKLILOYAL', trim(u.name) || ' ' || trim(u.last_name) || ' - old prices until 31 Jan 2027',
       'price_lock', NULL, 'user', u.id, DATE '2026-12-24', DATE '2027-01-31', true, false,
       '{"proteing_g_price":0.072,"carbs_g_price":0.036,"fat_g_price":0.048,"day_packaging_price":0,"recipe_packaging_price":1,"subrecipe_packaging_price":0,"single_meal_fee":1,"kcal_discount_start_kcal":1200,"kcal_discount_end_kcal":3000,"kcal_discount_max_pct":22,"free_delivery_from":25}'::jsonb
FROM public."user" u
WHERE u.id = ANY (ARRAY[]::uuid[])  -- the 27 client ids are kept out of the repo on purpose
  AND NOT EXISTS (SELECT 1 FROM public.promo_codes p WHERE p.user_id = u.id AND p.code = 'AKLILOYAL');
