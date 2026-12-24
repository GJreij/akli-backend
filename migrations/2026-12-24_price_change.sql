-- January 2027 price change (applied on SWITCH_DATE together with the
-- removal of free delivery). Existing orders keep the price they were paid at.
UPDATE public.macro_price
SET proteing_g_price      = 0.080,  -- was 0.072
    fat_g_price           = 0.055,  -- was 0.048
    kcal_discount_max_pct = 15,     -- was 22
    single_meal_fee       = 1.5,    -- was 1
    updated_at            = now()
WHERE id = 1;
