#include "pcs_current.h"
#include <math.h>
#include <stddef.h>

#ifdef PCS_LIVE_CONTROLLER
extern pcs_current_config pcs_live_config;
#define settings pcs_live_config
#else
#include "pcs_settings.h"
static const pcs_current_config settings = {
    .mode = PCS_CONTROL_MODE, .branches = PCS_PR_COUNT, .adc_max = PCS_ADC_MAX_CODE,
    .pwm_counts = PCS_PWM_COUNTS, .limit = PCS_COMPARE_LIMIT, .adc_lsb = PCS_ADC_LSB_V,
    .zero = PCS_ZERO_V, .gain = PCS_GAIN_V_A, .bus = PCS_BUS_V, .kp = PCS_KP,
    .copper = PCS_COPPER_OHM, .l_fs = PCS_L_TIMES_FS,
#if PCS_PR_COUNT > 0
    .b0 = PCS_B0_VALUES, .a1 = PCS_A1_VALUES, .a2 = PCS_A2_VALUES
#endif
};
#endif

void pcs_current_reset(pcs_current_state *state)
{
    if (state != NULL) {
        *state = (pcs_current_state){0};
    }
}

static int32_t quantize(pcs_real_t counts)
{
    if (counts >= settings.limit) return settings.limit;
    if (counts <= -settings.limit) return -settings.limit;
    pcs_real_t magnitude = counts < 0 ? -counts : counts;
    int32_t whole = (int32_t)magnitude;
    pcs_real_t part = magnitude - (pcs_real_t)whole;
    /* Nearest integer with ties to even, including negative half-counts. */
    if (part > (pcs_real_t)0.5 || (part == (pcs_real_t)0.5 && (whole % 2) != 0)) {
        ++whole;
    }
    return counts < 0 ? -whole : whole;
}

bool pcs_current_step(pcs_current_state *state, uint32_t adc_code,
                      pcs_real_t reference_a, pcs_real_t next_reference_a,
                      pcs_real_t grid_feedforward_v, int32_t *compare_out)
{
    if (compare_out == NULL) return false;
    *compare_out = 0;
    if (state == NULL || adc_code > settings.adc_max ||
        !isfinite(reference_a) || !isfinite(next_reference_a) || !isfinite(grid_feedforward_v)) {
        return false;
    }
    pcs_real_t measured = ((pcs_real_t)adc_code * settings.adc_lsb - settings.zero) / settings.gain;
    pcs_real_t error = reference_a - measured, next[4], wanted;
    if (settings.mode == 3) {
        wanted = grid_feedforward_v + settings.copper * measured + settings.l_fs * (next_reference_a - measured);
    } else {
        pcs_real_t resonant = 0;
        for (int k = 0; k < settings.branches; ++k) {
            next[k] = settings.b0[k] * (error - state->error_2) - settings.a1[k] * state->resonant_1[k]
                      - settings.a2[k] * state->resonant_2[k];
            resonant += next[k];
        }
        wanted = grid_feedforward_v + settings.kp * error + resonant;
    }
    pcs_real_t counts = wanted / settings.bus * settings.pwm_counts;
    if (!isfinite(counts)) return false;
    *compare_out = quantize(counts);
    if (settings.branches > 0) {
        state->error_2 = state->error_1;
        state->error_1 = error;
        for (int k = 0; k < settings.branches; ++k) {
            state->resonant_2[k] = state->resonant_1[k];
            state->resonant_1[k] = next[k];
        }
    }
    return true;
}
