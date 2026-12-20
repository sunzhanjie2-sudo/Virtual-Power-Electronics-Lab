/* Portable 1 ms supervisory task. All clocks are milliseconds, powers W.
   This is a reference firmware model. Inputs come from the virtual IO map. */
#ifndef PCS_SEQUENCE_H
#define PCS_SEQUENCE_H
#include <math.h>

typedef enum { OFF, AUX, BOOT, CHECK, PRE, MAIN, RAISE, SYNC_GRID,
               CONNECT, RAMP, RUN, STOPPING, STANDBY, FAULT } State;
typedef enum { OK, PRE_TIMEOUT, MAIN_TIMEOUT, BMS_LOST, GRID_LOST,
               BUS_HIGH, BUS_LOW, EXTERNAL_TRIP, BROWNOUT, GRID_TIMEOUT,
               CONTACT, DC_TIMEOUT, BAD_ADC, PLL_TIMEOUT, SUPPLY_LOST, CURRENT_TRIP } Reason;
typedef struct {
    double battery, target, power, capacitance, rpre, pre_pct, pre_ms,
           relay_ms, ramp_ms, boost_ms, aux_ms, bms_ms, boot_ms, bleed,
           pv, eta_pv, eta_dc, eta_chg, current_limit, grid_rms, grid_hz,
           gain, offset, lsb, maxcode, overvolt, sample_us, capture_us, ready_us,
           initial, grid_shift, ac_eff, recovery_ms, duration, cutoff;
    /* Timing in microseconds. The current path is the sum of matched phases. */
    double mcu, i_gain, i_zero, i_cutoff, i_capture, i_ready, end_scan, irq_delay, isr_us;
    double timer_mhz, top, tau_i, inductance, resistance, trip_hi, trip_lo;
} Spec;

typedef struct {
    int source, reset_n, bms_ok, ac_good, trip, fresh, start, stop, clear;
    int kp, kb, kg;
    double bus, phase_error;
} Inputs;

typedef struct {
    State state;
    Reason reason;
    int since, stable, cmd_p, cmd_b, cmd_g, enable_dc, enable_ac;
    double demand, reference;
} Control;

static void enter(Control *s, State dest, int t) {
    s->state=dest; s->since=t; s->stable=0;
}
static void inhibit(Control *s) {
    s->cmd_p=s->cmd_b=s->cmd_g=s->enable_dc=s->enable_ac=0;
    s->demand=0;
}
static void latch(Control *s, Reason cause, int t) {
    if (s->state!=FAULT) {
        s->reason=cause;
        enter(s,FAULT,t);
    }
    inhibit(s);
}

static void supervise(Control *s, const Inputs *u, const Spec *p, int t) {
    int age=t-s->since;
    if (s->state==FAULT) {
        int clearable=u->source && u->reset_n && !u->trip && u->fresh &&
            u->bms_ok && u->ac_good && !u->kp && !u->kb && !u->kg &&
            u->bus<p->overvolt && u->bus<1.07*p->target;
        s->stable=clearable ? s->stable+1 : 0;
        if (u->clear && s->stable>=p->recovery_ms) {
            s->reason=OK;
            enter(s,STANDBY,t);
        }
        return;
    }
    if (!u->source) {
        if (s->state>=PRE && s->state<=STOPPING) latch(s,SUPPLY_LOST,t);
        else if (s->state!=OFF) { inhibit(s); enter(s,OFF,t); }
        return;
    }
    if (s->state==OFF) { enter(s,AUX,t); return; }
    if (s->state>=BOOT && !u->reset_n) { latch(s,BROWNOUT,t); return; }
    if (s->state>=CHECK && u->trip) { latch(s,EXTERNAL_TRIP,t); return; }
    if (s->state>=CHECK && u->fresh && u->bus>=p->overvolt) { latch(s,BUS_HIGH,t); return; }
    if (s->state>=PRE && s->state<=STOPPING) {
        if (!u->fresh) { latch(s,BAD_ADC,t); return; }
        if (!u->bms_ok) { latch(s,BMS_LOST,t); return; }
        if (s->state>=CONNECT && !u->ac_good) { latch(s,GRID_LOST,t); return; }
        if (s->state>=RAMP && u->bus<0.82*p->target) { latch(s,BUS_LOW,t); return; }
        if ((s->state>=RAISE && !u->kb) || (s->state>=RAMP && !u->kg) ||
            (s->state==RAISE && age>p->relay_ms+5 && u->kp)) {
            latch(s,CONTACT,t); return;
        }
    }
    if (u->stop && s->state!=STOPPING && s->state>=BOOT && s->state<STANDBY) {
        if (s->state>=RAMP) enter(s,STOPPING,t);
        else { inhibit(s); enter(s,STANDBY,t); }
        return;
    }
    switch (s->state) {
    case AUX:
        if (u->reset_n) enter(s,BOOT,t);
        break;
    case BOOT:
        if (age>=p->boot_ms) enter(s,CHECK,t);
        break;
    case CHECK:
        if (u->kb || u->kg || u->kp) latch(s,CONTACT,t);
        else if (!u->fresh && age>=50) latch(s,BAD_ADC,t);
        else if (!u->bms_ok && age>=p->bms_ms+200) latch(s,BMS_LOST,t);
        else if (u->fresh && u->bms_ok && age>=15 && u->start) {
            s->cmd_p=1; enter(s,PRE,t);
        }
        break;
    case PRE:
        if (u->kp && u->bus>=p->battery*p->pre_pct/100) {
            s->cmd_b=1; enter(s,MAIN,t);
        } else if (age>=p->pre_ms) latch(s,PRE_TIMEOUT,t);
        break;
    case MAIN:
        if (u->kb) {
            s->cmd_p=0; s->enable_dc=1; s->reference=u->bus; enter(s,RAISE,t);
        } else if (age>=p->relay_ms+50) latch(s,MAIN_TIMEOUT,t);
        break;
    case RAISE:
        s->reference=fmin(p->target, s->reference+(p->target-p->battery)/p->boost_ms);
        s->stable=(fabs(u->bus-p->target)<=p->target*.012 && !u->kp) ? s->stable+1 : 0;
        if (s->stable>=25) { s->reference=p->target; enter(s,SYNC_GRID,t); }
        else if (age>p->boost_ms+400) latch(s,DC_TIMEOUT,t);
        break;
    case SYNC_GRID:
        if (u->ac_good && fabs(u->phase_error)<.035) s->stable++;
        else s->stable=0;
        if (s->stable>=60) { s->cmd_g=1; enter(s,CONNECT,t); }
        else if (age>500) latch(s,PLL_TIMEOUT,t);
        break;
    case CONNECT:
        if (fabs(u->phase_error)>.09) latch(s,PLL_TIMEOUT,t);
        else if (u->kg) { s->enable_ac=1; enter(s,RAMP,t); }
        else if (age>=p->relay_ms+50) latch(s,GRID_TIMEOUT,t);
        break;
    case RAMP:
        s->demand=p->power*fmin(1.,age/p->ramp_ms);
        if (age>=p->ramp_ms) enter(s,RUN,t);
        break;
    case STOPPING: {
        double step=fabs(p->power)/p->ramp_ms;
        s->demand=copysign(fmax(0.,fabs(s->demand)-step),s->demand);
        if (fabs(s->demand)<1e-7) {
            s->demand=0;
            if (++s->stable>=25) { inhibit(s); enter(s,STANDBY,t); }
        }
        break;
    }
    case STANDBY:
        if (age>p->relay_ms+5 && (u->kg||u->kb||u->kp)) latch(s,CONTACT,t);
        else if (u->start && age>p->relay_ms+5) enter(s,CHECK,t);
        break;
    default: break;
    }
}
/* F5 fast task. Positive battery current means discharge.
   Return the HIGH-side compare value. The plant enforces register limits.
   This file is the editable C99 firmware used by the virtual bench. */
static double bdc_isr(const Spec *p, double volts, double amps, double reference,
                      double load_w, double pv_w, double available_a, double *command_a) {
    double need=load_w-pv_w+volts*volts/p->bleed
               +(reference-volts)*p->capacitance*fmax(volts,1.)/.008;
    double request=(need>0 ? need/p->eta_dc : need*p->eta_chg)/p->battery;
    *command_a=fmax(-available_a,fmin(request,available_a));
    double u=p->battery-p->resistance*amps
             -p->inductance*(*command_a-amps)/(p->tau_i*1.e-6);
    return p->top*u/fmax(volts,1.);
}

/* Dual DSP application. Edit here, then compile inside the bench.
   Positive grid power exports to the grid. Registers are normalized duties.
   mem[] is private to each processor and clears on auxiliary power loss. */
#include "dsp_io.h"
#define PCS_DSP_APPLICATION 1
#define POWER_SCALE 1.0

/* Grid current PI + line voltage and inductance feed-forward. */
/* Feed-forward gains only. Blanking still runs in the PWM hardware model. */
#define BDC_COMP(io) ((io)->bdc_comp)
#define INV_COMP(io) ((io)->inv_comp)
#define RON_COMP(io) ((io)->ron_comp)
static void Grid_Current(DspIO *io) {
    double bus=fmax(ADC_Read(io,VBUS),1.);
    double peak=1.41421356237*bound(POWER_SCALE*io->demand_w/io->line_rms,
                                     -io->limit_a,io->limit_a);
    double a=io->theta+io->omega*io->act_delay;
    double sensed_phase=io->theta-io->omega*io->i_delay;
    double ref=peak*sin(sensed_phase);
    double err=ref-ADC_Read(io,IINV);
    double line=ADC_Read(io,VG)+1.41421356237*io->line_rms*
                 (sin(a)-sin(io->theta-io->omega*io->v_delay));
    double series=io->ac_r+2.*RON_COMP(io)*io->switch_r;
    double offset=0.;
    if(io->switch_v0>0. || io->diode_v0>0.) {
        /* HERIC bypass conducts through one IGBT and one diode. During the
           active interval forward power uses two IGBTs, reverse two diodes.
           Approximate active fraction from line voltage; smooth at +/-2 A. */
        double i=peak*sin(a), sign=bound(i/2.,-1.,1.);
        double devices=1.+sign*bound(line/bus,-1.,1.);
        series=io->ac_r+RON_COMP(io)*(devices*io->switch_r+(2.-devices)*io->diode_r);
        offset=RON_COMP(io)*sign*(devices*io->switch_v0+(2.-devices)*io->diode_v0);
    }
    double ff=line+peak*(series*sin(a)+io->omega*io->ac_l*cos(a))+offset;
    double raw=ff+io->kp*err+io->mem[0];
    double out=bound(raw,-io->mod_limit*bus,io->mod_limit*bus);
    if((raw-out)*err<=0.) io->mem[0]=bound(io->mem[0]+io->ki*err*io->dt,-80.,80.);
    if(INV_COMP(io)>0. && io->inv_blank>0.) {
        double trim=INV_COMP(io)*io->inv_blank*bound(ADC_Read(io,IINV)/2.,-1.,1.);
        PWM_SetDuty(io,INV,.5+.5*bound(out/bus+trim,-io->mod_limit,io->mod_limit));
    } else PWM_SetDuty(io,INV,.5+.5*out/bus);
    Watch(io,0,ref);
    Watch(io,1,err);
}

/* Perturb-and-observe voltage reference with a separate current loop per string. */
static void MPPT(DspIO *io,int n) {
    double *s=io->mem+2+6*n;  /* Vref, Pold, direction, next, I integral, mean P */
    double v=ADC_Read(io,n?VPV2:VPV1), i=ADC_Read(io,n?IB2:IB1);
    double bus=fmax(ADC_Read(io,VBUS),1.), nominal=io->vin[n];
    if(!s[0]) {s[0]=nominal; s[2]=1.; s[3]=io->now_us+io->track_period;}
    if(io->ramp<.99) {
        s[3]=io->now_us+io->track_period;
    } else {
        s[5]+=v*i;
        io->mem[14+n]+=1.;
    }
    if(io->now_us>=s[3] && io->ramp>=.99) {
        double avg=s[5]/io->mem[14+n];
        if(avg<s[1]) s[2]=-s[2];
        s[1]=avg; s[5]=0.;io->mem[14+n]=0.;
        s[0]=bound(s[0]+s[2]*io->step_v,.78*nominal,1.10*nominal);
        if(s[0]<=.78*nominal || s[0]>=1.10*nominal)s[2]=-s[2];
        s[3]=io->now_us+io->track_period;
    }
    double max_i=io->pv_limit*io->ramp;
    double err=v-s[0];
    s[4]=bound(s[4]+io->dt*12.*err,0.,max_i);
    double target=bound(s[4]+io->pv_c*err/.0012,0.,max_i);
    double u=v-io->pv_r*i-io->pv_l*(target-i)/io->pv_tau;
    PWM_SetDuty(io,n?BOOST2:BOOST1,1.-u/bus);
}

/* Called at the end of every completed main conversion frame.
   BDC returns the HIGH side duty. Stopping the ISR leaves the watchdog active. */
static void ADC_ISR(DspIO *io,const Spec *p,double reference,double load_w,
                    double pv_w,double available_a,double *command_a) {
    GPIO_Write(io,DEBUG_PIN,io->frame&1);
    GPIO_Write(io,FW_ENABLE,io->can_rx && io->can_value);
    double v=ADC_Read(io,VBUS);
    if(!io->enabled) {
        io->mem[20]=v;io->mem[21]=io->mem[22]=0.;
    }
    if(io->dc) {
        /* Use commanded active power and sampled PV power, not the plant's
           instantaneous internal port powers. Filter the double-line ripple. */
        double pv=0.;
        for(int n=0;n<2;n++) if(io->pmax[n]>0.)
            pv+=ADC_Read(io,n?VPV2:VPV1)*ADC_Read(io,n?IB2:IB1);
        io->mem[20]+=(v-io->mem[20])*fmin(1.,io->dt/.004);
        io->mem[21]+=(pv-io->mem[21])*fmin(1.,io->dt/.002);
        double error=reference-io->mem[20];
        if(io->enabled) io->mem[22]=bound(io->mem[22]+io->dt*error/.06,-10.,10.);
        double target=reference+io->mem[22]+v-io->mem[20];
        double w=io->enabled?POWER_SCALE*io->demand_w:0.;
        w+=(io->ac_r+2.*RON_COMP(io)*io->switch_r)*(w/io->line_rms)*(w/io->line_rms);
        double raw=bdc_isr(p,v,ADC_Read(io,IBAT),target,
                           w>=0?w/p->ac_eff:w*p->ac_eff,
                           p->eta_pv*io->mem[21],available_a,command_a);
        double duty=raw/p->top;
        if(BDC_COMP(io)>0. && io->bdc_blank>0.) {
            /* Smooth the sign over the estimated combined phase ripple.
               L is the equivalent inductance; the ADC measures total current. */
            double on=bound(1.-p->battery/p->target,0.,1.);
            double knee=fmax(2.,.7*p->battery*on*p->top*1e-6/(p->timer_mhz*p->inductance));
            duty-=BDC_COMP(io)*io->bdc_blank*bound(ADC_Read(io,IBAT)/knee,-1.,1.);
        }
        PWM_SetDuty(io,BDC,duty);
    }
    if(!io->enabled) {
        for(int j=0;j<16;j++) io->mem[j]=0.;
        Watch(io,0,0.); Watch(io,1,0.);
        return;
    }
    Grid_Current(io);
    for(int n=0;n<2;n++) if(io->pmax[n]>0.) MPPT(io,n);
}

/* Independent auxiliary ADC task. A wired permit and a delayed heartbeat
   deliberately travel through different paths. */
static void AUX_ISR(DspIO *io) {
    double leakage=fabs(ADC_Read(io,ILEAK));
    io->mem[0]=leakage>=io->leak_limit?io->mem[0]+1.:0.;
    GPIO_Write(io,AUX_PERMIT,io->mem[0]<io->leak_count);
    if(io->now_us>=io->mem[1]) {
        CAN_Send(io,io->gpio[AUX_PERMIT]);
        io->mem[1]=io->now_us+io->tx_period;
    }
    Watch(io,0,leakage);
    Watch(io,1,io->mem[0]);
}
#endif
