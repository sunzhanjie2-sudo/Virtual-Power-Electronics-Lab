/* Two virtual processors, four PWM time bases (including BDC), seven extra
   acquisition channels and a shared DC link. All absolute event times in us. */
#ifndef PCS_DSP_MODEL
#define PCS_DSP_MODEL
#include "dsp_io.h"
#define DSP_NA 1.e30
#define DSP_EPS 1.e-7
enum { LEAK_TRIP=16, LINK_TRIP, CPU_TRIP, GRID_TRIP, PV_TRIP, APP_TRIP };
typedef struct {
    double gain, offset, cutoff, capture, filtered, sample, due;
} DspChannel;
typedef struct {
    int active, online, aux_started, aux_stop, main_stop, lost, leak, pending, gate, error;
    int received, sent, in_flight, aux_fault, main_fault;
    FILE *aux_trace;
    DspIO main, aux;
    DspChannel adc[ADC_COUNT];
    /* Pin voltage associated with the last published conversion. Keep it
       separate from both the live analog pin and the next acquisition. */
    double held_v[ADC_COUNT];
    double aux_base, aux_boot, aux_period, aux_irq, aux_sample, aux_finish, aux_lsb, aux_max;
    double can_delay, timeout, last_rx, tx_due, watchdog, last_isr, leak_a, last_trip;
    double ac_limit, pv_limit, timer, top[3], period[3], shadow[3], cmp[3], due[3], loaded[3], base;
    double voc_ratio, voltage[2], current[2], line, mean_power;
    /* i1 enters the filter junction, i2 leaves for Grid_L. No EPS load. */
    int connected;
    double l1, l2, cf, rd, bridge_i, grid_i, cap_v, max_bridge_i;
    double sun, raw_leak, energy_ac, energy_pv, phase;
    double last_pv, last_load, interval_p, max_grid_i, max_pv_i;
    /* Accumulate over native substeps. A 10 kS/s display can otherwise alias
       capacitor current and attenuate short contact transients. */
    double tick_energy[512], tick_sq[512][3], interval_sq[3], sum_sq[3], rms[3];
    /* Times in us. Timer zero and the downstream update are distinct events. */
    double delay, bdc_dead, inv_dead;
    double applied[PWM_COUNT], flight[PWM_COUNT], arrival[PWM_COUNT];
} DspModel;
static DspModel d;
#include "pwm_plant.h"
static void gate_off(int j) {
    d.arrival[j]=DSP_NA;
    d.applied[j]=d.flight[j]=-1.;
}
static void gate_load(int j,double duty,double t) {
    if(duty<0. || d.pending) {gate_off(j);return;}
    if(!d.delay) {d.applied[j]=duty;return;}
    d.flight[j]=duty;
    d.arrival[j]=t+d.delay;
}
/* Duty estimate for the register display only. No power path uses this. */
static double effective(int j,double amps) {
    double v=d.applied[j];
    if(v<=0. || v>=1. || amps==0.)return v;
    double bias=j==BDC?d.bdc_dead:(j==INV?-d.inv_dead:0.);
    return bound(v+(amps>0.?bias:-bias),0.,1.);
}
static int read_dsp(const Spec *p) {
    DspIO *io=&d.main;
#define DGET(v) if(scanf("%lf",&(v))!=1 || !isfinite(v)) return 0
    DGET(io->ac_l);DGET(io->ac_r);DGET(io->limit_a);DGET(io->kp);DGET(io->ki);DGET(io->mod_limit);
    DGET(io->vin[0]);DGET(io->vin[1]);DGET(io->pmax[0]);DGET(io->pmax[1]);DGET(d.voc_ratio);
    DGET(io->pv_l);DGET(io->pv_r);DGET(io->pv_c);DGET(io->pv_limit);DGET(io->pv_tau);
    DGET(io->step_v);DGET(io->track_period);DGET(d.ac_limit);DGET(d.pv_limit);
    DGET(d.top[INV]);DGET(d.top[BOOST1]);d.top[BOOST2]=d.top[BOOST1];
    DGET(d.aux_boot);DGET(d.aux_period);DGET(d.aux_irq);DGET(d.aux_lsb);DGET(d.aux_max);
    DGET(d.aux.tx_period);DGET(d.can_delay);DGET(d.timeout);DGET(d.watchdog);
    DGET(d.leak_a);DGET(d.aux.leak_limit);DGET(d.aux.leak_count);
    DGET(d.delay);DGET(d.bdc_dead);DGET(d.inv_dead);
    DGET(io->bdc_comp);DGET(io->inv_comp);
    if(io->bdc_comp<0. || io->bdc_comp>1.5 || io->inv_comp<0. || io->inv_comp>4.)return 0;
    DGET(d.l1);DGET(d.l2);DGET(d.cf);DGET(d.rd);
    DGET(sw.ac.phase);DGET(sw.solar[0].phase);DGET(sw.solar[1].phase);
    sw.ac.phase/=360.;sw.solar[0].phase/=360.;sw.solar[1].phase/=360.;
    if(d.l1<=0. || d.l2<=0. || d.cf<=0. || d.rd<0. || io->ac_r<0.)return 0;
    if(p->timer_mhz<=0. || d.delay<0. || d.bdc_dead<0. || d.inv_dead<0. ||
       d.delay*p->timer_mhz>=fmin(p->top,fmin(d.top[0],d.top[1])) ||
       2.*d.bdc_dead*p->timer_mhz>=p->top || 2.*d.inv_dead*p->timer_mhz>=d.top[0])return 0;
    d.bdc_dead*=p->timer_mhz/p->top;
    d.inv_dead*=p->timer_mhz/d.top[INV];
    io->bdc_blank=d.bdc_dead;io->inv_blank=d.inv_dead;
    for(int j=0;j<PWM_COUNT;j++)gate_off(j);
    for(int j=0;j<ADC_COUNT;j++) {
        if(j==VBUS || j==IBAT)continue;
        DspChannel *s=&d.adc[j];
        DGET(s->gain);DGET(s->offset);DGET(s->cutoff);DGET(s->capture);
        if(s->gain<=0 || s->cutoff<=0)return 0;
        s->due=DSP_NA;
    }
#undef DGET
    if(io->ac_l<=0||io->pv_c<=0||io->pv_l<=0||d.aux_period<=0||d.aux_irq>=d.aux_period ||
       d.top[INV]<2||d.top[BOOST1]<2||d.voc_ratio<=1||d.watchdog<=0)return 0;
    d.timer=p->timer_mhz;
    io->dt=p->sample_us*1e-6;io->line_rms=p->grid_rms;io->omega=2*PI*p->grid_hz;
    for(int j=0;j<3;j++){
        d.period[j]=d.top[j]/d.timer;
        d.due[j]=DSP_NA;d.cmp[j]=d.shadow[j]=-1;
    }
    d.sun=1.;d.last_trip=-1;d.last_rx=d.last_isr=-DSP_NA;
    d.aux_sample=d.aux_finish=d.tx_due=DSP_NA;
    for(int n=0;n<2;n++) {
        d.voltage[n]=io->pmax[n]>0?io->vin[n]*d.voc_ratio:0.;
        d.adc[n?VPV2:VPV1].filtered=d.voltage[n];
    }
    d.active=1;
    return 1;
}
static void dsp_mute_ac(void) {
    /* Gate inhibition leaves coil energy in the freewheeling diodes. */
    for(int j=0;j<3;j++){d.cmp[j]=-1;d.due[j]=DSP_NA;d.shadow[j]=-1;gate_off(j);}
}
static void dsp_fault(int reason,double t) {
    if(!d.pending) {
        d.pending=reason;
        if(d.last_trip<0)d.last_trip=t;
    }
    dsp_mute_ac();
}
static int dsp_link(double t) {
    return d.aux_started && d.last_rx>=0 && t-d.last_rx<d.timeout-DSP_EPS;
}
static int dsp_watch(double t) {return d.online && t-d.last_isr>=d.watchdog-DSP_EPS;}
static void dsp_reset(void) {
    d.online=d.aux_started=d.aux_fault=d.main_fault=0;
    d.main.frame=d.aux.frame=0;
    d.aux.now_us=0.;
    d.aux_sample=d.aux_finish=d.tx_due=DSP_NA;
    d.last_rx=d.last_isr=-DSP_NA;
    for(int i=0;i<32;i++) d.main.mem[i]=d.aux.mem[i]=0.;
    for(int i=0;i<GPIO_COUNT;i++)d.main.gpio[i]=d.aux.gpio[i]=0;
    d.main.trip=d.aux.trip=d.main.can_value=0;
    for(int j=0;j<6;j++)d.adc[j].due=DSP_NA;
    dsp_mute_ac();
}
static void dsp_power(double t,int online,int main_ready) {
    if(online<0){if(d.online||d.aux_started)dsp_reset();return;}
    if(!d.aux_started && t+DSP_EPS>=online*100.+d.aux_boot) {
        d.aux_started=1;d.aux_base=t;
        d.aux_sample=t+d.adc[ILEAK].capture;d.aux_finish=t+d.aux_irq;
    }
    if(main_ready && !d.online){
        d.online=1;d.base=t;d.last_isr=t;
        clear_pwm();
    }
}
static void dsp_frame(double frame) {
    for(int j=0;j<6;j++) d.adc[j].due=frame+d.adc[j].capture;
}
static double dsp_deadline(double t) {
    double next=fmin(fmin(d.aux_sample,d.aux_finish),d.tx_due);
    for(int j=0;j<6;j++)next=fmin(next,d.adc[j].due);
    for(int j=0;j<3;j++)next=fmin(next,d.due[j]);
    for(int j=0;j<PWM_COUNT;j++)next=fmin(next,d.arrival[j]);
    if(d.online && !d.pending){
        if(d.last_isr+d.watchdog>t+DSP_EPS) next=fmin(next,d.last_isr+d.watchdog);
        if(d.last_rx>=0 && d.last_rx+d.timeout>t+DSP_EPS) next=fmin(next,d.last_rx+d.timeout);
    }
    return next;
}
static void dsp_adc(DspIO *io,int j,double lsb,double high) {
    DspChannel *s=&d.adc[j];
    d.held_v[j]=s->sample*s->gain+s->offset;
    io->code[j]=bound(nearbyint(d.held_v[j]/lsb),0.,high);
    io->value[j]=(io->code[j]*lsb-s->offset)/s->gain;
}
static void dsp_dispatch(double t) {
    for(int j=0;j<PWM_COUNT;j++) if(t+DSP_EPS>=d.arrival[j]) {
        d.applied[j]=d.flight[j];d.arrival[j]=DSP_NA;
    }
    DspIO *aux=&d.aux;
    if(t+DSP_EPS>=d.tx_due) {
        if(!d.lost){
            d.main.can_value=d.in_flight;
            d.last_rx=d.tx_due;
            d.received++;
        }
        d.tx_due=DSP_NA;
    }
    if(t+DSP_EPS>=d.aux_sample) {
        d.raw_leak=d.leak?d.leak_a:0.;
        d.adc[ILEAK].sample=d.adc[ILEAK].filtered;
        d.aux_sample=DSP_NA;
    }
    if(t+DSP_EPS>=d.aux_finish) {
        aux->frame++;
        aux->can_tx=0;
        if(!d.aux_stop) {
            dsp_adc(aux,ILEAK,d.aux_lsb,d.aux_max);
            aux->now_us=t;aux->dt=d.aux_period*1.e-6;aux->can_tx=0;
#ifdef PCS_DSP_APPLICATION
            AUX_ISR(aux);
#endif
            if(aux->invalid){d.error=1;return;}
            d.aux_fault=!aux->gpio[AUX_PERMIT] || aux->trip;
            if(d.aux_fault)dsp_fault(LEAK_TRIP,t);
            if(aux->can_tx) {
                d.sent++;
                if(!d.lost) {d.in_flight=aux->can_data;d.tx_due=t+d.can_delay;}
            }
        }
        double start=d.aux_base+(aux->frame-1)*d.aux_period;
        double sample[]={start,start+d.adc[ILEAK].capture,t,1000.*d.raw_leak,1000.*d.adc[ILEAK].sample,
            d.aux_stop?-1:aux->code[ILEAK],aux->value[ILEAK]*1000.,aux->watch[1],aux->gpio[AUX_PERMIT],
            aux->can_tx,aux->can_tx && !d.lost?d.tx_due:-1,d.aux_stop,aux->watch[0]};
        if(fwrite(sample,sizeof(sample),1,d.aux_trace)!=1)d.error=1;
        double frame=d.aux_base+aux->frame*d.aux_period;
        d.aux_sample=frame+d.adc[ILEAK].capture;d.aux_finish=frame+d.aux_irq;
    }
    if(d.online && d.last_rx>=0 && !dsp_link(t))dsp_fault(LINK_TRIP,t);
    if(d.online && d.last_rx<0 && t-d.base>=d.timeout-DSP_EPS)dsp_fault(LINK_TRIP,t);
    if(dsp_watch(t))dsp_fault(CPU_TRIP,t);
    for(int j=0;j<6;j++) if(t+DSP_EPS>=d.adc[j].due) {
        if(j==IINV)sw.capture_at=t;
        d.adc[j].sample=d.adc[j].filtered;d.adc[j].due=DSP_NA;
    }
    for(int j=0;j<3;j++) if(t+DSP_EPS>=d.due[j]) {
        d.cmp[j]=d.gate && !d.pending ? d.shadow[j] : -1.;
        gate_load(j,d.cmp[j]/d.top[j],t);
        if(d.cmp[j]>=0.)d.loaded[j]=d.due[j];
        d.due[j]=DSP_NA;
    }
}
static double dsp_edge(double t,int ch){
    return d.base+(floor((t-d.base+DSP_EPS)/d.period[ch])+1)*d.period[ch];
}
static double dsp_main_isr(const Spec *p,double t,double v,double amps,double vcode,double icode,
                    int run,double ref,double load,double pv,double available,double *cmd){
    DspIO *io=&d.main;
    if(d.main_stop)return -1.;
    io->now_us=t;io->frame++;d.last_isr=t;
    io->dc=run && !d.pending;io->enabled=io->dc && d.gate;
    io->can_rx=dsp_link(t);io->sun=d.sun;
    io->value[VBUS]=v;io->value[IBAT]=amps;io->code[VBUS]=vcode;io->code[IBAT]=icode;
    for(int j=0;j<6;j++)dsp_adc(io,j,p->lsb,p->maxcode);
    double elapsed=p->end_scan+p->irq_delay+p->isr_us;
    io->i_delay=(elapsed-d.adc[IINV].capture)*1e-6+1./(2*PI*d.adc[IINV].cutoff);
    io->v_delay=(elapsed-d.adc[VG].capture)*1e-6+1./(2*PI*d.adc[VG].cutoff);
    io->act_delay=(dsp_edge(t,INV)-t+.5*p->sample_us)*1e-6;
    io->theta=d.phase+io->omega*(t-floor((t+DSP_EPS)/100.)*100.)*1e-6;
    for(int j=0;j<PWM_COUNT;j++)io->duty[j]=-1.;
#ifdef PCS_DSP_APPLICATION
    ADC_ISR(io,p,ref,load,pv,available,cmd);
#endif
    if(io->invalid||!isfinite(*cmd)) d.error=1;
    d.main_fault=io->trip || (run && !io->gpio[FW_ENABLE]);
    if(d.main_fault)dsp_fault(APP_TRIP,t);
    if(!io->enabled || d.pending) dsp_mute_ac();
    else {
        for(int j=0;j<3;j++) {
            if(io->duty[j]<0 || (j>0 && io->pmax[j-1]<=0)) {
                d.cmp[j]=d.shadow[j]=-1.;d.due[j]=DSP_NA;gate_off(j);continue;
            }
            if(d.due[j]<DSP_NA){d.error=1;return -1.;}
            d.shadow[j]=round(d.top[j]*io->duty[j]);
            d.due[j]=dsp_edge(t,j);
        }
    }
    return io->duty[BDC]*p->top;
}
/* Coupled switching plant. The line is an ideal sine. PV source current
   meets the specified MPP at 1 sun; the two branches share only the bus. */
static double panel_i(double v,int n){
    const DspIO *io=&d.main;
    const double vm=io->vin[n]*(.92+.08*d.sun);
    double x=v/vm, im=d.sun*io->pmax[n]/io->vin[n];
    if(x<=1.) {double z=x*x*x*x*x;return im*(1.+.1*(1.-z*z));}
    return im*fmax(0.,1.-(x-1.)/(d.voc_ratio-1.));
}
static void lowpass(DspChannel *s,double value,double dt){
    s->filtered+=(value-s->filtered)*(-expm1(-dt*2*PI*s->cutoff));
}
/* Implicit midpoint on the same three states as current_chain.lcl_matrix.
   At the midpoint i1=b1-a1*vx, i2=b2+a2*vx and
   vx=vC(start)+(Rd+h/(2Cf))*(i1-i2). Solving this scalar junction
   equation avoids an explicit-Euler energy source in the resonant branch.
   Return bridge-side power. The grid port integrates vg*i2 separately. */
static double lcl_step(double h,double vg,double ub,int driving){
    if(!driving)d.bridge_i=0.;
    if(!d.connected)d.grid_i=0.;
    if(!driving && !d.connected)return 0.;
    double r=.5*d.main.ac_r;
    double a1=driving?h/(2.*d.l1+r*h):0.,a2=d.connected?h/(2.*d.l2+r*h):0.;
    double b1=d.bridge_i+a1*(ub-r*d.bridge_i);
    double b2=d.grid_i-a2*(vg+r*d.grid_i);
    double z=d.rd+.5*h/d.cf;
    double ic=(b1-b2-(a1+a2)*d.cap_v)/(1.+(a1+a2)*z);
    double vx=d.cap_v+z*ic, i1=b1-a1*vx, i2=b2+a2*vx;
    double old1=d.bridge_i,old2=d.grid_i;
    d.cap_v+=h*ic/d.cf;
    d.bridge_i=2.*i1-d.bridge_i;
    d.grid_i=2.*i2-d.grid_i;
    d.interval_p+=vg*i2*h;
    d.interval_sq[0]+=ramp_square(old1,i1)*h;
    d.interval_sq[1]+=ramp_square(old1-old2,ic)*h;
    d.interval_sq[2]+=ramp_square(old2,i2)*h;
    d.max_grid_i=fmax(d.max_grid_i,fabs(d.grid_i));
    d.max_bridge_i=fmax(d.max_bridge_i,fabs(d.bridge_i));
    return ub*i1;
}
static void dsp_step(const Spec *p,double bus,double t,double dt,double *load,double *pv){
    DspIO *io=&d.main;
    double vg=d.line*sin(2*PI*p->grid_hz*(t*1e-6+.5*dt)+p->grid_shift*PI/180.);
    double i0=d.bridge_i, vx=d.cap_v+d.rd*(i0-d.grid_i);
    int state=sw.ac.state, diode=(state==PWM_OFF || state==BLANK);
    double ub=terminal_v(state,bus,i0,vx), w=0.;
    /* Antiparallel diode conduction ends at zero current. A blocked bridge
       leaves the line-side L2/Cf/Rd loop intact while Kgrid is still closed. */
    if(diode && i0!=0.) {
        double h=-i0*d.l1/(ub-vx-.5*io->ac_r*i0);
        if(h>0. && h<dt) {
            w=lcl_step(h,vg,ub,1)*h/dt;
            d.bridge_i=0.;
            lcl_step(dt-h,vg,0.,0);
        } else w=lcl_step(dt,vg,ub,1);
        if(i0*d.bridge_i<0.)d.bridge_i=0.;
    } else w=lcl_step(dt,vg,ub,!diode);
    *load=w>=0?w/p->ac_eff:w*p->ac_eff;
    *pv=0.;
    if(fabs(d.bridge_i)>=d.ac_limit)dsp_fault(GRID_TRIP,t+dt*1e6);
    for(int n=0;n<2;n++) {
        double v=d.voltage[n], old=d.current[n], mid=0.;
        int s=sw.solar[n].state;
        if((s!=PWM_OFF || old>0.) && io->pmax[n]>0) {
            double u=s==1?0.:bus;
            double i=old+dt*(v-u-io->pv_r*old)/(io->pv_l+.5*dt*io->pv_r);
            mid=.5*(old+fmax(0.,i));
            if(i<0.)mid*=old/(old-i);
            d.current[n]=fmax(0.,i);
            *pv+=p->eta_pv*mid*u;
            d.max_pv_i=fmax(d.max_pv_i,i);
            if(i>=d.pv_limit)dsp_fault(PV_TRIP,t+dt*1e6);
        } else d.current[n]=0.;
        if(io->pmax[n]>0.)d.voltage[n]=fmax(0.,v+dt*(panel_i(v,n)-mid)/io->pv_c);
        DspChannel *sv=&d.adc[n?VPV2:VPV1], *si=&d.adc[n?IB2:IB1];
        sv->filtered=filter_ramp(sv->filtered,v,d.voltage[n],dt,sv->cutoff);
        si->filtered=filter_ramp(si->filtered,old,d.current[n],dt,si->cutoff);
    }
    lowpass(&d.adc[VG],vg,dt);
    DspChannel *s=&d.adc[IINV];
    s->filtered=filter_ramp(s->filtered,i0,d.bridge_i,dt,s->cutoff);
    lowpass(&d.adc[ILEAK],d.leak?d.leak_a:0.,dt);
    d.energy_ac+=*load*dt;d.energy_pv+=*pv*dt;
    if(!isfinite(d.bridge_i)||!isfinite(d.grid_i)||!isfinite(d.cap_v)||
       !isfinite(d.voltage[0])||!isfinite(d.voltage[1]))d.error=1;
}
static void dsp_power_average(const Spec *p,int k,double *pa,double *pp){
    int n=(int)round(1./(DT*p->grid_hz));
    if(n<1 || n>512){ d.error=1;return; }
    d.mean_power+=(d.interval_p-d.tick_energy[k%n])/(n*DT);
    d.tick_energy[k%n]=d.interval_p;
    for(int j=0;j<3;j++){
        d.sum_sq[j]+=d.interval_sq[j]-d.tick_sq[k%n][j];
        d.tick_sq[k%n][j]=d.interval_sq[j];
        d.interval_sq[j]=0.;
        d.rms[j]=sqrt(fmax(0.,d.sum_sq[j])/(n*DT));
    }
    /* Rebase once per period to avoid stale round-off after an open circuit. */
    if(k%n==n-1){
        d.mean_power=0.;
        for(int j=0;j<3;j++)d.sum_sq[j]=0.;
        for(int i=0;i<n;i++){
            d.mean_power+=d.tick_energy[i]/(n*DT);
            for(int j=0;j<3;j++)d.sum_sq[j]+=d.tick_sq[i][j];
        }
    }
    /* The rolling wattmeter continues during passive charging and after Trip. */
    *pa=d.mean_power;
    *pp=d.energy_pv/DT;
    d.last_pv=*pp;d.last_load=d.energy_ac/DT;
    d.interval_p=d.energy_pv=d.energy_ac=0.;
}
static void dsp_trace_frame(double *out){
    double x[]={d.main.code[VG],d.main.code[IINV],d.main.code[VPV1],d.main.code[IB1],
        d.main.code[VPV2],d.main.code[IB2],d.main.watch[0],d.main.watch[1],
        d.shadow[0],d.due[0]>=DSP_NA?-1:d.due[0],d.cmp[0],
        d.shadow[1],fmin(d.due[1],d.due[2])>=DSP_NA?-1:fmin(d.due[1],d.due[2]),d.cmp[1],d.shadow[2],d.cmp[2],
        d.main.mem[2],d.main.mem[8],d.main.gpio[DEBUG_PIN],d.main.frame,d.received};
    if(d.main_stop){
        for(int j=0;j<6;j++)x[j]=-1.;
        x[8]=x[9]=x[11]=x[12]=x[14]=-1.;
    }
    for(unsigned i=0;i<sizeof(x)/sizeof(*x);i++)out[i]=x[i];
}
static double dsp_pin(int ch) {
    const DspChannel *s=&d.adc[ch];
    return s->filtered*s->gain+s->offset;
}
static int dsp_trace(FILE *stream,double t,const Spec *p,double ibat_pin,double bdc_cmp,double amps,double bus) {
    const int main_valid=d.main.frame>0, aux_valid=d.aux.now_us>0.;
    double vg=d.line*sin(2*PI*p->grid_hz*t*1e-6+p->grid_shift*PI/180.);
    double ic=d.bridge_i-d.grid_i, vr=ic*d.rd, vx=d.cap_v+vr;
    double duty=effective(INV,d.bridge_i);
    /* With an open port its ideal winding carries no current and has no drop. */
    double ub=terminal_v(sw.ac.state,bus,d.bridge_i,vx), out=d.connected?vg:vx;
    double a[]={vg,d.bridge_i,ub,
        d.voltage[0],d.current[0],d.voltage[1],d.current[1],d.main.mem[2],d.main.mem[8],
        d.cmp[0],d.cmp[1],d.cmp[2],d.main.watch[0],d.main.watch[1],
        d.main.frame,d.aux.frame,d.main.gpio[DEBUG_PIN],d.aux.gpio[AUX_PERMIT],d.sent,d.received,
        d.last_rx<0?-1:t-d.last_rx,dsp_link(t),d.aux.value[ILEAK]*1000.,aux_valid?d.aux.code[ILEAK]:-1.,
        d.aux.watch[1],d.pending,d.last_trip,d.sun,d.last_load,d.last_pv,d.main_stop,d.aux_stop,
        d.max_grid_i,d.max_pv_i,d.last_isr<0?-1:t-d.last_isr,d.last_isr<0?0:dsp_watch(t),
        d.main.value[IINV],d.main.value[VG],d.main.gpio[FW_ENABLE],d.main.can_value,
        /* Continuous front-end outputs. VBUS is already in the base record. */
        dsp_pin(VG),dsp_pin(IINV),dsp_pin(VPV1),dsp_pin(IB1),dsp_pin(VPV2),dsp_pin(IB2),
        ibat_pin,dsp_pin(ILEAK),d.leak?d.leak_a*1000.:0.,
        d.held_v[VG],d.held_v[IINV],d.held_v[VPV1],d.held_v[IB1],d.held_v[VPV2],
        d.held_v[IB2],d.held_v[VBUS],d.held_v[IBAT],d.held_v[ILEAK],
        main_valid?d.main.code[VG]:-1.,main_valid?d.main.code[IINV]:-1.,
        main_valid?d.main.code[VPV1]:-1.,main_valid?d.main.code[IB1]:-1.,
        main_valid?d.main.code[VPV2]:-1.,main_valid?d.main.code[IB2]:-1.,
        main_valid?d.main.code[IBAT]:-1.,
        d.main.value[VPV1],d.main.value[IB1],d.main.value[VPV2],d.main.value[IB2],d.main.value[IBAT],
        bdc_cmp<0?-1.:100.*bdc_cmp/p->top,
        d.cmp[INV]<0?-1.:100.*d.cmp[INV]/d.top[INV],
        d.cmp[BOOST1]<0?-1.:100.*d.cmp[BOOST1]/d.top[BOOST1],
        d.cmp[BOOST2]<0?-1.:100.*d.cmp[BOOST2]/d.top[BOOST2],
        bdc_cmp<0?-1.:100.*effective(BDC,amps),
        100.*duty,100.*d.applied[BOOST1],100.*d.applied[BOOST2],
        d.grid_i,ic,d.cap_v,vr,vx,out,ub-vx,vx-out,vg*d.grid_i,d.max_bridge_i,
        d.rms[0],d.rms[1],d.rms[2],
        abs(sw.ac.state)==1,sw.ac.state==0,sw.ac.state==BLANK,
        sw.solar[0].state==1,sw.solar[1].state==1,
        sw.amps[0],sw.amps[1],sw.amps[2],sw.amps[3],
        sw.leg[0].state==1,sw.leg[1].state==1,sw.leg[2].state==1,sw.leg[3].state==1,
        d.online && sw.capture_at>=d.base ? d.adc[IINV].sample*d.adc[IINV].gain+d.adc[IINV].offset : -DSP_NA};
    double gates[GATE_COUNT];
    gate_levels(gates);
    /* The PV and high-side bits already occupy their legacy columns in a. */
    return fwrite(a,sizeof(a),1,stream)==1 && fwrite(gates,sizeof(double),10,stream)==10;
}
#endif
