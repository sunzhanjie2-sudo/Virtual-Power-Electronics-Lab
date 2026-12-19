/* C99 control experiment for the 6 kW HERIC project.
 * Change ENABLE_FIFTH from 0 to 1 and run the same project again.
 * F12 supplies pcs_current.h and project-specific pcs_settings.h when compiling.
 * Positive bridge current flows toward the grid. Voltage is in V, current in A.
 */
#include "pcs_current.h"
#include "pcs_settings.h"
#include <math.h>
#include <stddef.h>

#define ENABLE_FIFTH 0

void pcs_current_reset(pcs_current_state *state)
{
    if (state) *state = (pcs_current_state){0};
}

bool pcs_current_step(pcs_current_state *state, uint32_t adc_code,
                      pcs_real_t reference_a, pcs_real_t next_reference_a,
                      pcs_real_t grid_feedforward_v, int32_t *compare_out)
{
    (void)next_reference_a;
    if (!compare_out) return false;
    *compare_out = 0;
    if (!state || adc_code > PCS_ADC_MAX_CODE) return false;
    pcs_real_t current = ((pcs_real_t)adc_code * PCS_ADC_LSB_V - PCS_ZERO_V) / PCS_GAIN_V_A;
    pcs_real_t error = reference_a - current, resonant = 0;
#if PCS_PR_COUNT > 0
    static const int order[] = PCS_PR_ORDERS;
    static const pcs_real_t b0[] = PCS_B0_VALUES, a1[] = PCS_A1_VALUES, a2[] = PCS_A2_VALUES;
    for (int k = 0; k < PCS_PR_COUNT; ++k) {
        if (order[k] == 5 && !ENABLE_FIFTH) continue;
        pcs_real_t y = b0[k] * (error - state->error_2)
                       - a1[k] * state->resonant_1[k] - a2[k] * state->resonant_2[k];
        state->resonant_2[k] = state->resonant_1[k];
        state->resonant_1[k] = y;
        resonant += y;
    }
#endif
    state->error_2 = state->error_1;
    state->error_1 = error;
    pcs_real_t voltage = grid_feedforward_v + PCS_KP * error + resonant;
    pcs_real_t counts = voltage / PCS_BUS_V * PCS_PWM_COUNTS;
    if (!isfinite(counts)) return false;
    if (counts > PCS_COMPARE_LIMIT) counts = PCS_COMPARE_LIMIT;
    if (counts < -PCS_COMPARE_LIMIT) counts = -PCS_COMPARE_LIMIT;
    *compare_out = (int32_t)nearbyint((double)counts);
    return true;
}
