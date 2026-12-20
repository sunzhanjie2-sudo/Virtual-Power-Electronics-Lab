/* Center-aligned carriers. Times are absolute us. Advance the circuit to the
   next edge, not merely to the nearest integration or ADC clock. */
#ifndef PCS_PWM_PLANT_H
#define PCS_PWM_PLANT_H
enum { PWM_OFF=2, BLANK=3 };
typedef struct {
    double phase, deadline, duty;
    int state, sign;
} Carrier;

/* Shared gate monitor order: HERIC, BDC low/high, then the two PV gates.
   These are delayed binary commands. A conducting diode is not a gate. */
enum { GATE_COUNT=16, FIRST_GATE=16, CAP_I=FIRST_GATE+GATE_COUNT,
       CAP_MS, N_ENVELOPE };
static struct {
    Carrier ac, solar[2], leg[4];
    int count, error, network;
    double terminal;
    double amps[4], capture_at;
    FILE *envelope, *detail;
    double start, stop, low[N_ENVELOPE], high[N_ENVELOPE];
} sw;

static int read_legs(void) {
    sw.capture_at=-DSP_NA;
    if(scanf("%d",&sw.count)!=1 || sw.count<1 || sw.count>4)return 0;
    for(int j=0;j<4;j++){
        if(scanf("%lf",&sw.leg[j].phase)!=1)return 0;
        sw.leg[j].phase/=360.;
    }
    return 1;
}
static void clear_pwm(void){
    sw.ac.deadline=sw.solar[0].deadline=sw.solar[1].deadline=0.;
    for(int n=0;n<sw.count;n++)sw.leg[n].deadline=0.;
}
/* Turn-off is immediate after gate propagation. A new device waits for
   its dead time. During the two gaps the diode path follows the current. */
static int carrier(Carrier *c,double t,double base,double period,double duty,int sign,double dead){
    if(t+DSP_EPS<c->deadline && duty==c->duty && sign==c->sign)return c->state;
    c->duty=duty;c->sign=sign;
    if(duty<=0. || duty>=1.) {
        c->deadline=DSP_NA;
        return c->state=duty<0.?PWM_OFF:(duty==0.?0:sign);
    }
    const double width=period*duty, start=period*(.5-.5*duty);
    double u=t-base+period*c->phase-start;
    double off=u-period*floor((u+DSP_EPS)/period);
    /* The low interval straddles timer zero. Shorter pulses are suppressed. */
    double next;
    if(off+DSP_EPS<width){
        c->state=off+DSP_EPS<dead?BLANK:sign;
        next=c->state==BLANK?fmin(width,dead):width;
    }else{
        c->state=off+DSP_EPS<width+dead?BLANK:0;
        next=c->state==BLANK?fmin(period,width+dead):period;
    }
    c->deadline=t+(next-off);
    return c->state;
}
static int inverter(double t) {
    double duty=d.applied[INV], mod=2.*duty-1.;
    return carrier(&sw.ac,t,d.base+d.delay,d.period[INV],
        duty<0.?-1.:fabs(mod),mod<0.?-1:1,d.inv_dead*d.period[INV]);
}
static double next_switch(const Spec *p,double t,double base,double battery_duty) {
    double next=DSP_NA;
    if(d.active){
        inverter(t);
        next=sw.ac.deadline;
        for(int j=0;j<2;j++){
            carrier(&sw.solar[j],t,d.base+d.delay,d.period[BOOST1+j],d.applied[BOOST1+j],1,0.);
            next=fmin(next,sw.solar[j].deadline);
        }
    }
    double period=p->top/p->timer_mhz;
    for(int n=0;n<sw.count;n++){
        Carrier *c=&sw.leg[n];
        carrier(c,t,base+d.delay,period,battery_duty,1,d.bdc_dead*period);
        next=fmin(next,c->deadline);
    }
    return next;
}
/* Mean-square on one linear current ramp, including the ripple term. */
static double ramp_square(double initial,double mid) {
    double a=mid-initial;
    return mid*mid+a*a/3.;
}
/* Exact one-pole response to a linear input between successive solver states. */
static double filter_ramp(double y,double a,double b,double h,double fc){
    double x=h*2*PI*fc;
    if(x<=0.)return y;
    double gain=-expm1(-x);
    return y+gain*(a-y)+(b-a)*(x<1.e-5?x*(.5-x/6.):1.-gain/x);
}
static double terminal_v(int state,double bus,double current,double vx){
    if(sw.network)return sw.terminal;
    if(state==PWM_OFF || state==BLANK)
        return current>0.?-bus:current<0.?bus:vx;
    return state*bus;
}
static void gate_levels(double *out){
    const int state=sw.ac.state;
    out[0]=out[3]=(state==1);
    out[1]=out[2]=(state==-1);
    out[4]=out[5]=(state==0);
    for(int j=0;j<4;j++){
        out[6+j] = j<sw.count && sw.leg[j].state==0;
        out[10+j]= j<sw.count && sw.leg[j].state==1;
    }
    out[14]=sw.solar[0].state==1;
    out[15]=sw.solar[1].state==1;
}
static void capacitor_step(double current, double dt){
    if(current<sw.low[CAP_I])sw.low[CAP_I]=current;
    if(current>sw.high[CAP_I])sw.high[CAP_I]=current;
    sw.low[CAP_MS]+=current*current*dt/1.e-4;
}
static void extrema(double bus,double ibat,double ub,double pin_i){
    double x[CAP_I]={d.bridge_i,d.grid_i,d.bridge_i-d.grid_i,ub,bus,ibat,
        d.current[0],d.current[1],d.adc[IINV].filtered*d.adc[IINV].gain+d.adc[IINV].offset,
        pin_i,d.voltage[0],d.voltage[1],sw.amps[0],sw.amps[1],sw.amps[2],sw.amps[3]};
    gate_levels(x+FIRST_GATE);
    for(int k=0;k<CAP_I;k++){
        if(x[k]<sw.low[k])sw.low[k]=x[k];
        if(x[k]>sw.high[k])sw.high[k]=x[k];
    }
}
static void begin_record(void){
    for(int k=0;k<N_ENVELOPE;k++){sw.low[k]=DSP_NA;sw.high[k]=-DSP_NA;}
    sw.low[CAP_MS]=0.;
}
static void end_record(void){
    sw.high[CAP_MS]=sw.low[CAP_MS];
    if(fwrite(sw.low,sizeof(sw.low),1,sw.envelope)!=1 ||
       fwrite(sw.high,sizeof(sw.high),1,sw.envelope)!=1)sw.error=1;
}
#endif
