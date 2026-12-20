/* C99 event-driven modified nodal analysis. All quantities SI.
   Circuit topology is supplied entirely as an indexed terminal list.
   Branch signs: current entering terminal a, drop V(a)-V(b). */
#include <stdio.h>
#include <math.h>
#include <string.h>
#include <stdlib.h>
#ifdef _WIN32
#include <io.h>
#include <fcntl.h>
#endif
#ifdef PCS_MNA_CORE
/* The dual DSP product has at most four BDC legs and two PV inputs. */
#define NP 64
#define NN 40
#else
#define NP 128
#define NN 128
#endif
#define ND 32
#define NG 96
#define NX (NP+NN+1)
#ifndef PI
#define PI 3.14159265358979323846
#endif
#define NEVER 1e30
#define EPS_T 1e-13
#define GOFF 1.e-8
enum { R, L, C, VS, IS, DIODE, MOS, IGBT, PV };
typedef struct {
    int kind,a,b,gate,idx,pair,open;
    double value,rs,state,older,amp,hz,phase,vf,rd,vce,mutual;
    double g,j;
} Element;
typedef struct {
    char name[48];
    int gate[3], sense, pa, pb, cycle, sample;
    double period, carrier, dead, bias, depth, frequency, angle;
    double ref, step_at, after, kp, ki, lower, upper;
    double measured, target, duty, mem[8];
    double start, enter, leave, next;
} Driver;
typedef struct {
    double t;
    int nodes, parts;
    const char (*node)[48], (*ref)[48];
    const double *v, *i;
} Readings;
static double voltage(const Readings *io, const char *name) {
    for (int i=0; i<=io->nodes; ++i) if (!strcmp(name,io->node[i])) return io->v[i];
    return NAN;
}
static double current(const Readings *io, const char *name) {
    for (int i=0; i<io->parts; ++i) if (!strcmp(name,io->ref[i])) return io->i[i];
    return NAN;
}
#ifndef PCS_MNA_CORE
#include "network_control.h"
#endif

static int nn, np, ng, nd, nx, limit, rows, iterations, changes, retries, restarts;
static double maxstep, endtime, now, previous, worst;
static char node[NN+1][48], ref[NP][48];
static Element part[NP];
static Driver drive[ND];
static int gate[NG+1], requested[NG+1];
static double pending[NG+1];
static double A[NX][NX], rhs[NX], x[NX], guess[NX], amp[NP];
static double slope[NP], offset[NP];
static int valid(double d) {return isfinite(d) && fabs(d)<1e13;}
static int read_case(void) {
    if (scanf("%d%d%d%d%d%lf%lf",&nn,&np,&ng,&nd,&limit,&maxstep,&endtime)!=7
        ||nn<1||nn>NN||np<1||np>NP||ng<0||ng>NG||nd<0||nd>ND
        ||limit<1||limit>500000||!(maxstep>EPS_T && endtime+EPS_T>=maxstep)) return 0;
    nx=nn;
    for(int i=0;i<=nn;i++) if(scanf("%47s",node[i])!=1)return 0;
    for(int i=0;i<np;i++) {
        Element *e=part+i;
        if(scanf("%47s%d%d%d%d%lf%lf%lf%lf%lf%lf%lf%lf%lf%d%lf",ref[i],
            &e->kind,&e->a,&e->b,&e->gate,&e->value,&e->rs,&e->state,&e->amp,
            &e->hz,&e->phase,&e->vf,&e->rd,&e->vce,&e->pair,&e->mutual)!=16
            ||e->kind<0||e->kind>PV||e->a<0||e->a>nn||e->b<0||e->b>nn||e->a==e->b
            ||e->gate<0||e->gate>ng||e->pair>=np||e->pair< -1)return 0;
        if(e->kind==VS||e->kind==L||e->kind==C||(e->kind==R&&e->value==0))
            e->idx=++nx;
        e->older=e->state;
        if(e->kind==L)amp[i]=e->state;
        if(e->kind==C||e->kind==VS) {
            double v=e->kind==C?e->state:e->value+e->amp*sin(e->phase);
            if(!e->b)guess[e->a]=v;
            else if(!e->a)guess[e->b]=-v;
        }
    }
    for(int i=1;i<=ng;i++)pending[i]=NEVER;
    for(int i=0;i<nd;i++) {
        Driver *p=drive+i;
        if(scanf("%47s%d%d%d%lf%lf%lf%lf%lf%lf%lf%d%d%d%lf%lf%lf%lf%lf%lf%lf",p->name,
            p->gate,p->gate+1,p->gate+2,&p->period,&p->carrier,&p->dead,&p->bias,
            &p->depth,&p->frequency,&p->angle,&p->sense,&p->pa,&p->pb,&p->ref,
            &p->step_at,&p->after,&p->kp,&p->ki,&p->lower,&p->upper)!=21)return 0;
        for(int j=0;j<3;j++)if(p->gate[j]<0||p->gate[j]>ng)return 0;
        if(!(p->period>EPS_T)||p->pa<0||p->pb<0||p->pb>nn||
            p->pa>nn+(p->sense==2?np:0)||(p->sense==2&&p->pa>=np))return 0;
    }
    return 1;
}
/* i = g*v+j on the active segment. An on-state MOS channel is bidirectional.
   The antiparallel diode remains available during dead time. */
static void linear(const Element *e,double v,double *g,double *j) {
    *g=GOFF; *j=0.;
    if(e->open){*g=0.;return;}
    if(e->kind==PV) {
        *g=e->amp*(v< -e->value?1./(e->vf-e->value):.04/e->value);
        *j=e->amp+*g*e->value;
    } else if(e->kind==DIODE) {
        if(v>e->vf){*g+=1./e->rd;*j=-e->vf/e->rd;}
    } else {
        if(gate[e->gate]){
            if(e->kind==MOS)*g+=1./e->value;
            else if(v>e->vce){*g+=1./e->value;*j=-e->vce/e->value;}
        }
        if(v< -e->vf){*g+=1./e->rd;*j=e->vf/e->rd;}
    }
}
static int solve(void) {
    /* Ground (index zero) is never pivoted. */
    for(int k=1;k<=nx;k++) {
        int r=k;
        for(int j=k+1;j<=nx;j++) if(fabs(A[j][k])>fabs(A[r][k]))r=j;
        if(!(fabs(A[r][k])>1e-18))return 0;
        if(k!=r) {
            for(int j=k;j<=nx;j++){double tmp=A[k][j];A[k][j]=A[r][j];A[r][j]=tmp;}
            double tmp=rhs[k];rhs[k]=rhs[r];rhs[r]=tmp;
        }
        for(int j=k+1;j<=nx;j++) {
            if(A[j][k]==0.)continue;
            double m=A[j][k]/A[k][k];
            for(int t=k+1;t<=nx;t++)A[j][t]-=m*A[k][t];
            rhs[j]-=m*rhs[k];
        }
    }
    for(int j=nx;j>=1;j--) {
        double y=rhs[j];
        for(int t=j+1;t<=nx;t++)y-=A[j][t]*x[t];
        x[j]=y/A[j][j];
        if(!valid(x[j]))return 0;
    }
    return 1;
}
static void assemble(double time,double b0,double b1,double b2) {
    for(int i=0;i<=nx;i++){memset(A[i],0,(nx+1)*sizeof(double));rhs[i]=0.;}
    for(int i=0;i<np;i++) {
        Element *e=part+i;
        int a=e->a,b=e->b,k=e->idx;
        if(k) {
            A[a][k]+=1.;A[b][k]-=1.;
            if(e->kind==L && (e->open || !b0)) {
                A[k][k]=1.;rhs[k]=e->state;continue;
            }
            A[k][a]=1.;A[k][b]=-1.;
            double h=b1*e->state+b2*e->older;
            if(e->kind==VS)rhs[k]=e->value+e->amp*sin(2.*PI*e->hz*time+e->phase);
            else if(e->kind==L) {
                A[k][k]=-e->rs-b0*e->value;
                rhs[k]=e->value*h;
                if(e->pair>=0) {
                    Element *other=part+e->pair;
                    A[k][other->idx]=-b0*e->mutual;
                    rhs[k]+=e->mutual*(b1*other->state+b2*other->older);
                }
            } else if(e->kind==C) {
                A[k][k]=-e->rs-(b0?1./(b0*e->value):0.);
                rhs[k]=b0?-h/b0:e->state;
            }
        } else {
            if(e->kind==R){e->g=1./e->value;e->j=0.;}
            else if(e->kind==IS){e->g=0.;e->j=e->value+e->amp*sin(2.*PI*e->hz*time+e->phase);}
            else linear(e,guess[a]-guess[b],&e->g,&e->j);
            A[a][a]+=e->g;A[b][b]+=e->g;A[a][b]-=e->g;A[b][a]-=e->g;
            rhs[a]-=e->j;rhs[b]+=e->j;
        }
    }
}
/* Project KCL onto the Newton direction. After one iteration the linear
   constraints hold along the entire segment. Bisection prevents cycling
   when several body diodes change their active segment together. */
static double projected(double alpha) {
    double val=0.;
    for(int i=0;i<np;i++) {
        Element *e=part+i;
        int k=e->idx;
        double v0=guess[e->a]-guess[e->b], dv=x[e->a]-x[e->b]-v0;
        if(k) val+=dv*(guess[k]+alpha*(x[k]-guess[k]));
        else {
            double g=e->g,j=e->j,v=v0+alpha*dv;
            if(e->kind>=DIODE)linear(e,v,&g,&j);
            val+=dv*(g*v+j);
        }
    }
    return val;
}
static int advance(double t,double dt,int restart) {
    double b0=0.,b1=0.,b2=0.;
    if(dt>0.) {
        double r=(restart||previous<=0.||dt>2.*previous)?0.:dt/previous;
        b0=(1.+2.*r)/(dt*(1.+r));
        b1=-(1.+r)/dt;b2=r*r/(dt*(1.+r));
    }
    for(int it=0;it<64;it++) {
        iterations++;
        assemble(t,b0,b1,b2);
        if(!solve())return -1;
        int changed=0;
        for(int i=0;i<np;i++) {
            Element *e=part+i;
            double v=x[e->a]-x[e->b];
            slope[i]=e->g;offset[i]=e->j;
            if(e->kind>=DIODE){
                linear(e,v,slope+i,offset+i);
                if(fabs((slope[i]-e->g)*v+offset[i]-e->j)>1e-9)changed=1;
            }
        }
        if(changed){
            double alpha=1.;
            if(it>=1 && projected(1.)>0. && projected(0.)<0.) {
                double l=0.,h=1.;
                for(int n=0;n<24;n++){
                    double m=.5*(l+h);
                    if(projected(m)>0.)h=m;else l=m;
                }
                alpha=h;
            }
            for(int j=1;j<=nx;j++)guess[j]+=alpha*(x[j]-guess[j]);
            continue;
        }
        double residual[NN+1]={0};
        for(int i=0;i<np;i++) {
            Element *e=part+i;
            double v=x[e->a]-x[e->b];
            amp[i]=e->idx?x[e->idx]:slope[i]*v+offset[i];
            residual[e->a]+=amp[i];residual[e->b]-=amp[i];
            if(!valid(amp[i]))return -3;
        }
        for(int i=0;i<=nn;i++)worst=fmax(worst,fabs(residual[i]));
        memcpy(guess,x,(nx+1)*sizeof(double));
        return 1;
    }
    return -2;
}
static void accept(double dt) {
    for(int i=0;i<np;i++){
        Element *e=part+i;
        if(e->kind==C||e->kind==L){
            e->older=e->state;
            e->state=e->kind==L?amp[i]:x[e->a]-x[e->b]-e->rs*amp[i];
        }
    }
    previous=dt;
}
#ifndef PCS_MNA_CORE
static void request(int k,int on,double delay) {
    if(!k||requested[k]==on)return;
    requested[k]=on;
    pending[k]=on?now+delay:NEVER;
    if(!on)gate[k]=0;
}
static int cycle(Driver *p) {
    p->start=(p->cycle-p->carrier)*p->period;
    Readings data={now,nn,np,node,ref,guess,amp};
    double mod=p->bias+p->depth*sin(2.*PI*p->frequency*(p->start+.5*p->period)+p->angle);
    p->target=now+EPS_T>=p->step_at?p->after:p->ref;
    p->measured=p->sense==1?guess[p->pa]-guess[p->pb]:p->sense==2?amp[p->pa]:0.;
    double duty=controller_update(p,&data,mod);
    if(!isfinite(duty))return 0;
    p->duty=fmin(p->upper,fmax(p->lower,duty));
    double width=fabs(p->duty);
    p->enter=p->start+.5*(1.-width)*p->period;
    p->leave=p->start+.5*(1.+width)*p->period;
    p->next=p->start+p->period;
    p->sample++;
    return 1;
}
static int drive_all(double *next) {
    int before[NG+1],updated=0;
    memcpy(before,gate,sizeof(gate));
    for(int i=0;i<nd;i++) {
        Driver *p=drive+i;
        if(!p->sample) {
            if(!cycle(p))return -1;
        } else if(now+EPS_T>=p->next){
            double last=p->duty;
            p->cycle++;
            if(!cycle(p))return -1;
            if(last!=p->duty)updated=1;
        }
        int pulse=now+EPS_T>=p->enter && now+EPS_T<p->leave;
        int which=pulse?(p->duty>=0.?0:1):(p->gate[2]?2:1);
        for(int j=0;j<3;j++){
            double delay=p->dead;
            if(now==0.){
                double since=pulse?p->enter:(now>=p->leave?p->leave:p->leave-p->period);
                delay=fmax(0.,delay+since);
            }
            request(p->gate[j],j==which,delay);
        }
        if(p->enter>now+EPS_T)*next=fmin(*next,p->enter);
        if(p->leave>now+EPS_T)*next=fmin(*next,p->leave);
        *next=fmin(*next,p->next);
    }
    for(int k=1;k<=ng;k++) {
        if(pending[k]<=now+EPS_T){gate[k]=1;pending[k]=NEVER;}
        *next=fmin(*next,pending[k]);
    }
    return memcmp(before,gate,sizeof(gate))?1:updated?2:0;
}
static int emit(void) {
    double buf[1+NN+NP+NG+ND];
    int n=0;
    if(++rows>limit)return 0;
    buf[n++]=now*1e6;
    for(int i=1;i<=nn;i++)buf[n++]=x[i];
    for(int i=0;i<np;i++)buf[n++]=amp[i];
    for(int i=1;i<=ng;i++)buf[n++]=gate[i];
    for(int i=0;i<nd;i++)buf[n++]=drive[i].duty;
    return fwrite(buf,sizeof(double),n,stdout)==(size_t)n;
}
int main(void) {
#ifdef _WIN32
    _setmode(_fileno(stdout),_O_BINARY);
#endif
    if(!read_case())return 2;
    int restart=1;
    while(1) {
        double event=endtime;
        int changed=drive_all(&event);
        if(changed<0)return 7;
        if(changed==1||now==0.) {
            int ok=advance(now,0.,1);
            if(ok<0) {
                /* Series inductors can have an indeterminate internal voltage
                   at fixed current. Use a vanishing BE interval for the
                   algebraic output only. Never advance stored energy here. */
                ok=advance(now,fmin(1.e-11,maxstep*.0001),1);
                restarts++;
            }
            if(ok<0) {fprintf(stderr,"edge %.12g %d\n",now*1e6,ok);return 3;}
            if(!emit())return 5;
            if(changed)changes++;
            restart=1;
        }
        else if(changed==2 && !emit())return 5;
        if(now>=endtime-EPS_T)break;
        double to=fmin(now+maxstep,event);
        if(event-to<EPS_T)to=event;
        int ok=0;
        for(int trial=0;trial<10;trial++){
            if(to-now<=EPS_T*.1)break;
            ok=advance(to,to-now,restart||trial);
            if(ok>0)break;
            retries++;
            to=.5*(now+to);
        }
        if(ok<=0){fprintf(stderr,"step %.12g %d\n",now*1e6,ok);return 4;}
        accept(to-now);
        now=to;
        if(!emit())return 5;
        restart=0;
    }
    if(fflush(stdout))return 6;
    fprintf(stderr,"%d %d %d %d %d %.15g\n",rows,iterations,changes,retries,restarts,worst);
    return 0;
}
#endif
