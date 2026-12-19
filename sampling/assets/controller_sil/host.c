/* Independent C process, one firmware invocation per accepted ADC conversion.
   stdout is the data channel. Firmware diagnostics can use stderr. */
#include "pcs_current.h"
#include <inttypes.h>
#include <math.h>
#include <stdio.h>

pcs_current_config pcs_live_config;

static int read_real(pcs_real_t *result)
{
    double v;
    if (scanf("%lf", &v) != 1 || !isfinite(v)) return 0;
    *result = (pcs_real_t)v;
    return isfinite(*result);
}

int main(void)
{
    pcs_current_config *p = &pcs_live_config;
    if (scanf("%d%d%" SCNu32 "%" SCNd32 "%" SCNd32, &p->mode, &p->branches, &p->adc_max,
              &p->pwm_counts, &p->limit) != 5 || p->mode < 1 || p->mode > 3 ||
        p->branches < 0 || p->branches > 4 || (p->mode != 2 && p->branches != 0)) return 2;
    pcs_real_t *fields[] = {&p->adc_lsb, &p->zero, &p->gain, &p->bus, &p->kp, &p->copper, &p->l_fs};
    for (unsigned i = 0; i < sizeof fields / sizeof fields[0]; ++i)
        if (!read_real(fields[i])) return 2;
    if (p->gain <= 0 || p->bus <= 0 || p->limit <= 0 || p->limit > p->pwm_counts) return 2;
    for (int k = 0; k < p->branches; ++k)
        if (!read_real(&p->b0[k]) || !read_real(&p->a1[k]) || !read_real(&p->a2[k])) return 2;
    pcs_current_state state;
    pcs_current_reset(&state);
    printf("PCS-SIL/1 %d\n", (int)(8 * sizeof(pcs_real_t)));
    fflush(stdout);
    uint32_t adc;
    pcs_real_t reference, next_reference, grid;
    while (scanf("%" SCNu32, &adc) == 1) {
        if (!read_real(&reference) || !read_real(&next_reference) || !read_real(&grid)) return 3;
        int32_t compare = 0;
        if (!pcs_current_step(&state, adc, reference, next_reference, grid, &compare)) return 4;
        printf("%" PRId32 "\n", compare);
        if (fflush(stdout) != 0) return 5;
    }
    return feof(stdin) ? 0 : 3;
}
