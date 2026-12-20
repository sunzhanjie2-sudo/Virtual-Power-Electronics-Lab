/* Portable behavioral HAL for the two scheduled C tasks. Units are SI
   except for explicitly named clocks and time stamps. No device SDK needed. */
#ifndef PCS_DSP_IO
#define PCS_DSP_IO
#include <math.h>
enum { VG, IINV, VPV1, IB1, VPV2, IB2, VBUS, IBAT, ILEAK, ADC_COUNT };
enum { INV, BOOST1, BOOST2, BDC, PWM_COUNT };
enum { FW_ENABLE, AUX_PERMIT, DEBUG_PIN, GPIO_COUNT };
typedef struct {
    double value[ADC_COUNT], code[ADC_COUNT], duty[PWM_COUNT], watch[2];
    int gpio[GPIO_COUNT], trip, can_tx, can_data, invalid;
    double now_us, dt, demand_w, line_rms, omega, theta, v_delay, i_delay, act_delay;
    double ac_l, ac_r, kp, ki, limit_a, mod_limit;
    double bdc_comp, inv_comp, bdc_blank, inv_blank, ron_comp;
    double switch_r, switch_v0, diode_r, diode_v0;
    double vin[2], pmax[2], pv_l, pv_r, pv_c, pv_limit, pv_tau, step_v, track_period;
    double leak_limit, leak_count, tx_period, ramp, sun;
    int enabled, dc, frame, can_rx, can_value;
    /* Persistent firmware storage, separate for each processor. */
    double mem[32];
} DspIO;
static double bound(double x,double lo,double hi) {return fmin(hi,fmax(lo,x));}
static double ADC_Read(const DspIO *io,int ch) {return io->value[ch];}
static int ADC_Code(const DspIO *io,int ch) {return (int)io->code[ch];}
static void PWM_SetDuty(DspIO *io,int ch,double value) {
    if(ch<0 || ch>=PWM_COUNT || !isfinite(value)) {io->invalid=1;return;}
    io->duty[ch]=bound(value,0.,1.);
}
static void GPIO_Write(DspIO *io,int pin,int value) {
    if(pin<0 || pin>=GPIO_COUNT) {io->invalid=1;return;}
    io->gpio[pin]=(value!=0);
}
static void Watch(DspIO *io,int slot,double value) {
    if(slot<0 || slot>=2 || !isfinite(value)) {io->invalid=1;return;}
    io->watch[slot]=value;
}
static void CAN_Send(DspIO *io,int word) {io->can_tx=1;io->can_data=word;}
static void DSP_Trip(DspIO *io) {io->trip=1;}
#endif
