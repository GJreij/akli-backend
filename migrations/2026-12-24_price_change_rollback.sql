-- Restores the macro_price row as it was before 2026-12-24_price_change.sql.
-- Full old row:
-- {"id":1,"created_at":"2025-11-10T17:32:39.948886+00:00","updated_at":"2026-09-08T08:28:22.475673",
--  "proteing_g_price":0.072,"carbs_g_price":0.036,"fat_g_price":0.048,"day_packaging_price":0,
--  "recipe_packaging_price":1,"subrecipe_packaging_price":0,"delivery_price":2,"swap_fee_price":0,
--  "edit_fee_price":0,"minimum_order_price":5,"single_meal_fee":1,"kcal_discount_start_kcal":1200,
--  "kcal_discount_end_kcal":3000,"kcal_discount_max_pct":22}
-- Free delivery from $25 is code: also revert the matching commit.
UPDATE public.macro_price
SET proteing_g_price      = 0.072,
    fat_g_price           = 0.048,
    kcal_discount_max_pct = 22,
    single_meal_fee       = 1,
    updated_at            = now()
WHERE id = 1;
