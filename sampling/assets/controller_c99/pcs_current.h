#ifndef PCS_CURRENT_H
#define PCS_CURRENT_H

#include <stdbool.h>
#include <stdint.h>
#include <float.h>

#ifdef PCS_REAL32
#if FLT_RADIX != 2 || FLT_MANT_DIG != 24
#error PCS_REAL32 requires binary32 float
#endif
typedef float pcs_real_t;
#else
#if FLT_RADIX != 2 || DBL_MANT_DIG != 53
#error The reference mode requires binary64 double
#endif
typedef double pcs_real_t;
#endif

typedef struct {
    pcs_real_t error_1, error_2;
    pcs_real_t resonant_1[4], resonant_2[4];
} pcs_current_state;

/* The host supplies one configuration per experiment; the exported firmware may
   instead use the compile-time constants in pcs_settings.h. */
typedef struct {
    int mode, branches;
    uint32_t adc_max;
    int32_t pwm_counts, limit;
    pcs_real_t adc_lsb, zero, gain, bus, kp, copper, l_fs;
    pcs_real_t b0[4], a1[4], a2[4];
} pcs_current_config;

void pcs_current_reset(pcs_current_state *state);
/* Call once for each accepted IINV interrupt. Output is a signed bridge command. */
bool pcs_current_step(pcs_current_state *state, uint32_t adc_code,
                      pcs_real_t reference_a, pcs_real_t next_reference_a,
                      pcs_real_t grid_feedforward_v, int32_t *compare_out);

#endif
